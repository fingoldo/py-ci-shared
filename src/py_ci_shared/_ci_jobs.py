"""What each job of a GitHub Actions workflow installs and which Python code it starts, in the order of its steps.

The gates that compare the two share this walk. It follows the shell: variables, functions, ``cd``, subshells, ``$(...)``, ``bash -c``, heredocs, and the
shell scripts and composite actions of the repository. A job is walked once for each combination of its matrix, without the steps whose ``if:`` is surely
false. Every start of Python code is recorded with a copy of what is installed by then.

Not followed: loop variables, ``$GITHUB_ENV``, ``xargs``, and what the image of a ``container:`` already holds. What is installed into a virtual environment
counts for the whole job.
"""

from __future__ import annotations

import functools
import itertools
import os
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional

import yaml

from ._ci_commands import ShellCall, Start, UvCall, leading_options, program, shell_call, start_of, unwrapped, uv_call, uv_run_command
from ._ci_install_parts import RULE_UNPARSED, Installer, Provided, Repo, pip_uninstall
from ._ci_markers import Version, python_version
from ._ci_uv import lock, own_environment, run_environment, sync, working_directory
from ._core import Finding, SourceError, read_source
from ._core.lockstep import in_step, once_in_step
from ._shell_blocks import TOP_LEVEL, Statement, parse_shell
from ._shell_words import Value, Variables, WordReader, assignments, is_known, shown, unknown
from ._workflow_reader import RUNNER_NAMES, UNKNOWN, condition, load_yaml, matrix_contexts, runner_system, substituted, truth, yaml_problem
from .ci_workflow_paths import workflow_files

#: remote composite actions whose install command is known: ``owner/repo/path`` -> the ``run:`` it executes.
#: tests/test_ci_install_covers_conftest.py holds the install-pyutilz entry equal to this repo's own action.yml.
KNOWN_ACTIONS: dict[str, tuple[str, dict[str, str]]] = {
    "fingoldo/py-ci-shared/.github/actions/install-pyutilz": (
        'uv pip install --system "./pyutilz[${INPUTS_PYUTILZ_EXTRAS}]" -e "${INPUTS_PROJECT_EXTRAS}"',
        {"INPUTS_PYUTILZ_EXTRAS": "pyutilz-extras", "INPUTS_PROJECT_EXTRAS": "project-extras"},
    ),
}

#: owners (or ``owner/repo/path``) of remote actions that install no Python package into the job's interpreter.
_QUIET_ACTIONS = frozenset(
    {
        "actions", "astral-sh", "github", "codecov", "docker", "pypa", "softprops", "peaceiris", "dorny", "step-security",
        "EnricoMi", "peter-evans", "mikepenz", "irongut", "marocchino", "reviewdog", "pre-commit", "zizmorcore", "rhysd",
        "crate-ci", "codespell-project", "dtolnay", "Swatinem", "subosito", "browser-actions", "ncipollo", "jlumbroso",
        "fingoldo/py-ci-shared/.github/actions/upload-codecov", "fingoldo/py-ci-shared/.github/workflows",
    }
)  # fmt: skip

_UNKNOWN_INSTALLERS = (
    ("poetry", "install"), ("poetry", "add"), ("pipenv", "install"), ("pipenv", "sync"), ("conda", "install"), ("conda", "create"),
    ("conda", "env"), ("mamba", "install"), ("mamba", "create"), ("mamba", "env"), ("micromamba", "install"), ("micromamba", "create"),
    ("pdm", "install"), ("pdm", "sync"), ("hatch", "env"), ("pip-sync", ""), ("easy_install", ""), ("pixi", "install"),
)  # fmt: skip

OUTSIDE = Path("/__outside_the_checkout__")  # stands for every folder that only the running job knows
_DEEPEST = 12  # scripts and functions inside each other
_PIP = re.compile(r"pip3?(\.\d+)?")
_PIP_VALUED = frozenset("--python --proxy --log --retries --timeout --exists-action --trusted-host --cert --client-cert --cache-dir".split())
_TOOL_VALUED = frozenset("--from --spec --with -w --with-editable --with-requirements --python -p --pip-args --index --index-url".split())
#: Modules that are started for what their command line does, like the program of the same name.
_AS_PROGRAMS = frozenset({"pip", "uv", "tox", "nox", "pipx", "poetry", "pdm", "hatch", "pipenv"})
#: Variables that decide what a started program finds.
_PASSED_ON = ("PYTHONPATH", "PYTEST_ADDOPTS")
_PYTEST_IN_CODE = re.compile(r"""["']-m["']\s*,\s*["']pytest["'](?P<args>(?:\s*,\s*(?:"[^"\n]*"|'[^'\n]*'))*)(?P<more>\s*[,+])?""")
_APART = ("--isolated", "--with", "-w", "--with-editable", "--with-requirements")


# --------------------------------------------------------------------------------------------------------------------
# what a walk finds


@dataclass(frozen=True)
class Started:
    """One start of Python code, with what the job has installed by then."""

    line: int
    start: Start
    command: str
    cwd: Path
    provided: Provided = field(hash=False)
    python: Version = None
    system: Optional[str] = None
    environment: tuple[tuple[str, str], ...] = ()  # PYTHONPATH and PYTEST_ADDOPTS, where they are set
    probe: bool = False  # the job goes on when it fails

    def variable(self, name: str) -> str:
        return dict(self.environment).get(name, "")

    def search_path(self) -> list[Path]:
        """The folders that PYTHONPATH names; ``D:/a:src`` holds two of them."""
        return [directory(self.cwd, one) for one in re.findall(r"(?:(?<![^:;])[A-Za-z]:(?=[\\/]))?[^:;]+", self.variable("PYTHONPATH"))]


@dataclass
class Job:
    """One job of a workflow, the findings of all its matrix combinations together."""

    workflow: str  # its path in the repository
    name: str
    starts: list[Started] = field(default_factory=list)
    delegated: list[tuple[int, str]] = field(default_factory=list)  # tox, nox and ``make test``: (line, command)
    asides: list[tuple[int, str, str]] = field(default_factory=list)  # starts that no gate can judge: (line, command, why)

    @property
    def key(self) -> str:
        """``ci.yml::test``, the name of the job in an ``acknowledge`` map."""
        return f"{Path(self.workflow).name}::{self.name}"

    def aside(self, line: int, command: str, why: str) -> None:
        if (line, command, why) not in self.asides:
            self.asides.append((line, command, why))


def rows_text(versions: Collection[Version], systems: Collection[Optional[str]], every: Collection[Optional[str]]) -> str:
    """`` (python 3.8, 3.11 on Windows)``: the rows of a matrix that a finding is about, with their systems when there are others in *every*."""
    known = ", ".join(f"{major}.{minor}" for major, minor in sorted({version[:2] for version in versions if version is not None}))
    names = sorted({RUNNER_NAMES[system] for system in systems if system}) if set(systems) != set(every) else []
    text = " ".join([*([f"python {known}"] if known else []), *([f"on {', '.join(names)}"] if names else [])])
    return f" ({text})" if text else ""


# --------------------------------------------------------------------------------------------------------------------
# the state of a script


class _Function(NamedTuple):
    body: Sequence[Statement]
    place: Callable[[int], int]


@dataclass
class _Shell:
    """The state of a running script; a child shell gets a copy."""

    cwd: Path
    variables: Variables
    place: Callable[[int], int]  # the line of the workflow for a line of the script
    quiet: bool = False  # the job goes on when a command of the script fails
    functions: dict[str, _Function] = field(default_factory=dict)
    folders: list[Path] = field(default_factory=list)  # of pushd
    before: Optional[Path] = None  # where ``cd -`` leads
    args: Optional[list[str]] = None  # $1, $2, ...
    script: str = ""  # $0

    def copy(self) -> _Shell:
        return replace(self, variables=self.variables.copy(), functions=dict(self.functions), folders=list(self.folders))

    def fixed(self) -> dict[str, Value]:
        """What the shell itself sets."""
        held: dict[str, Value] = {"PWD": self.cwd.as_posix()}
        if self.script:
            held.update({"0": self.script, "BASH_SOURCE": self.script})
        if self.args is not None:
            held.update({"@": self.args, "*": self.args, "#": str(len(self.args))})
            held.update({str(n): text for n, text in zip(range(1, 10), [*self.args, *[""] * 9])})
        return held


class _Act(NamedTuple):
    """One command with its surroundings."""

    shell: _Shell
    line: int
    within: tuple[int, ...] = ()
    quiet: bool = False  # the job goes on when it fails
    fed: str = ""  # its standard input
    given: Mapping[str, str] = {}
    said: tuple[str, ...] = ()  # the command line for a message

    def variable(self, name: str) -> Optional[str]:
        """The value that a program started here finds in its environment."""
        if name in self.given:
            return self.given[name]
        try:
            value = self.shell.variables.value(name, self.within)
        except KeyError:
            return None
        return unknown(f"${name}") if value is None else value if isinstance(value, str) else " ".join(value)


_SCRIPTS = itertools.count(1)


@functools.lru_cache(maxsize=4096)
def _statements(text: str) -> tuple[Statement, ...]:
    """The commands of a script, its bodies numbered apart from those of any other script. A PowerShell line goes on behind a backtick."""
    first = next(_SCRIPTS) * 1_000_000
    lines = re.sub(r"(?m)(?<=[ \t])`[ \t]*$", r"\\", text).splitlines()
    return tuple(
        replace(one, within=tuple(first + body for body in one.within), subshells=tuple(first + body for body in one.subshells)) for one in parse_shell(lines)
    )


def _functions(statements: Sequence[Statement], place: Callable[[int], int]) -> dict[str, _Function]:
    found: dict[str, _Function] = {}
    for name in dict.fromkeys(one.function for one in statements if one.function):
        body = [one for one in statements if one.function == name]
        outer = len(os.path.commonprefix([one.within for one in body]))
        inner = [
            replace(one, function="", within=one.within[outer:], subshells=tuple(sub for sub in one.subshells if sub in one.within[outer:])) for one in body
        ]
        found[name] = _Function(inner, place)
    return found


def directory(cwd: Path, target: str) -> Path:
    """Where ``cd target`` lands; a folder that only the running job knows is outside the checkout."""
    if target.startswith("~"):
        target = unknown("home") + target[1:]
    if is_known(target):
        return Path(os.path.normpath(cwd / target))
    tail = target.rpartition("\x00")[2].strip("/\\")
    return OUTSIDE / tail if tail else OUTSIDE


def _shown(argv: Sequence[str]) -> str:
    """A command line for a message, cut when it is long."""
    text = shown(" ".join(argv)).split("\n")[0]
    return text if len(text) <= 120 else text[:117] + "..."


# --------------------------------------------------------------------------------------------------------------------
# what a command prints


def _find(args: Sequence[str]) -> Optional[str]:
    pattern = next((args[at + 1] for at, arg in enumerate(args[:-1]) if arg in ("-name", "-iname")), None)
    return f"{args[0]}/{pattern}" if pattern is not None and not args[0].startswith("-") else None


def _printf(args: Sequence[str]) -> Optional[str]:
    if not args or args[0].count("%") != args[0].count("%s") or args[0].count("%s") > 1:
        return None
    return args[0].replace("\\n", "\n").replace("%s", " ".join(args[1:])).strip("\n")


def _words(args: Sequence[str]) -> list[str]:
    return [arg for arg in args if not re.match(r"-\w", arg)]


#: What a few commands print that scripts use inside ``$(...)``, None when it cannot be told. They get their arguments and the folder they run in.
_PRINTS: dict[str, Callable[[Sequence[str], Path], Optional[str]]] = {
    "basename": lambda args, _: re.sub(f"{re.escape(args[1])}$" if len(args) > 1 else "$", "", args[0].rstrip("/").rpartition("/")[2]) if args else None,
    "dirname": lambda args, _: (args[0].rpartition("/")[0] or ".") if args else None,
    "echo": lambda args, _: " ".join(_words(args)),
    "find": lambda args, _: _find(args) if args else None,
    "ls": lambda args, _: "\n".join(_words(args)) or None,
    "printf": lambda args, _: _printf(args),
    "pwd": lambda args, cwd: cwd.as_posix(),
    "readlink": lambda args, cwd: directory(cwd, _words(args)[0]).as_posix() if _words(args) else None,
    "realpath": lambda args, cwd: directory(cwd, _words(args)[0]).as_posix() if _words(args) else None,
    "which": lambda args, _: args[-1] if args else None,
}
_SILENT = frozenset({"set", "true", ":", "false", "test", "[", "[[", "mkdir", "rm", "cp", "mv", "touch", "chmod", "shopt", "trap", "wait", "exit", "return"})
#: Commands that hand on what the command in front of them prints.
_FILTERS = frozenset({"head", "tail", "sort", "uniq"})


def _joined(printed: Sequence[Optional[str]], what: str) -> str:
    """What the commands of a ``$(...)`` print together."""
    pieces = [text for text in printed if text]
    return pieces[0] if len(pieces) == 1 else "\n".join(pieces) if all(is_known(text) for text in pieces) else unknown(f"$({what[:60]})")


# --------------------------------------------------------------------------------------------------------------------
# the walk of one job


@dataclass(frozen=True)
class _Scope:
    """What the steps of a job, or of a composite action, see."""

    names: Mapping[str, Any]  # what an expression can name
    environment: Mapping[str, str]
    lines: Sequence[str]  # the file that holds the steps
    workdir: str = ""
    shell: str = ""
    at: int = 0  # the line of the workflow that uses the action
    quiet: bool = False
    depth: int = 0

    def names_with(self, environment: Mapping[str, str]) -> dict[str, Any]:
        return {**self.names, **{f"env.{name.lower()}": text if is_known(text) else UNKNOWN for name, text in environment.items()}}


def _environment(block: Any, names: Mapping[str, Any]) -> dict[str, str]:
    """The variables of an ``env:`` block."""
    return {str(name): substituted(value, names) for name, value in block.items()} if isinstance(block, dict) else {}


class _Walk:
    """Runs the steps of one job for one combination of its matrix."""

    def __init__(self, repo: Repo, job: Job, system: Optional[str]) -> None:
        self.repo = repo
        self.job = job
        self.system = system
        self.python: Version = None
        self.provided = Provided()
        self.depth = 0

    # -- steps ----------------------------------------------------------------------------------------------------------

    def steps(self, steps: Any, scope: _Scope) -> None:
        for step in steps if isinstance(steps, list) else []:
            if isinstance(step, dict) and not ("if" in step and truth(condition(step["if"], scope.names)) is False):
                quiet = scope.quiet or truth(condition(step.get("continue-on-error"), scope.names)) is True
                inside = replace(scope, quiet=quiet, environment={**scope.environment, **_environment(step.get("env"), scope.names)})
                if step.get("uses"):
                    self.action(str(step["uses"]), step, inside)
                if isinstance(step.get("run"), str):
                    self.run(step, inside)

    def run(self, step: Mapping[str, Any], scope: _Scope) -> None:
        names = scope.names_with(scope.environment)
        line = scope.at or self.line_of(step, "run", scope)
        folder = directory(self.repo.root, substituted(step.get("working-directory") or scope.workdir or ".", names))
        text = substituted(step["run"], names)
        shell = _Shell(folder, self.variables(scope.environment), (lambda _: line) if scope.at else (lambda n: line + n), scope.quiet)
        if str(step.get("shell") or scope.shell).startswith("python"):
            self.start(Start("code", text), _Act(shell, line, quiet=scope.quiet, said=("python",)))
        else:
            self.script(text, shell)

    def line_of(self, step: Mapping[str, Any], key: str, scope: _Scope) -> int:
        """The line on which the value of *key* begins."""
        line: int = getattr(step, "key_lines", {}).get(key, getattr(step, "line", 1))
        header = scope.lines[line - 1] if 0 < line <= len(scope.lines) else ""
        return line + (1 if re.search(r":\s*[|>][-+\d]*\s*(#.*)?$", header) else 0)

    def variables(self, environment: Mapping[str, str]) -> Variables:
        runner = {"GITHUB_WORKSPACE": self.repo.root.as_posix(), **({"RUNNER_OS": RUNNER_NAMES[self.system]} if self.system else {})}
        return Variables({**runner, **environment})

    # -- actions --------------------------------------------------------------------------------------------------------

    def action(self, uses: str, step: Mapping[str, Any], scope: _Scope) -> None:
        names = scope.names_with(scope.environment)
        given = step.get("with")
        inputs = {str(name): substituted(value, names) for name, value in given.items()} if isinstance(given, dict) else {}
        line = scope.at or getattr(step, "key_lines", {}).get("uses", 1)
        key = uses.split("@", 1)[0].rstrip("/")
        if uses.startswith("./"):
            self.local_action(uses, inputs, line, scope)
        elif "setup-python" in key or "setup-uv" in key:
            self.set_python(inputs)
        elif key in KNOWN_ACTIONS:
            command, wanted = KNOWN_ACTIONS[key]
            environment = {name: inputs.get(given_as, unknown(given_as)) for name, given_as in wanted.items()}
            self.script(command, _Shell(self.repo.root, self.variables(environment), lambda _: line, scope.quiet))
        elif not uses.startswith("docker://") and not _is_quiet(key):
            self.provided.unresolved.append(f"action {key} may install packages; its steps are not read")

    def set_python(self, inputs: Mapping[str, str]) -> None:
        """``actions/setup-python`` and ``astral-sh/setup-uv``: of several versions the last one is the default."""
        asked = inputs.get("python-version", "").split("\n")
        path = self.repo.root / inputs.get("python-version-file", "")
        if path.name == ".python-version" and path.is_file():
            try:
                asked = read_source(path).split("\n")
            except SourceError as exc:
                self.repo.unreadable(path, exc)
        versions = [text for text in asked if text.strip()]
        if versions:
            self.python = python_version(versions[-1])

    def local_action(self, uses: str, inputs: Mapping[str, str], line: int, scope: _Scope) -> None:
        folder = self.repo.root / uses
        path = next((path for path in (folder / "action.yml", folder / "action.yaml") if path.is_file()), None)
        if path is None:
            self.provided.unresolved.append(f"local action {uses} has no action.yml")
            return
        loaded = read_yaml(self.repo, path)
        runs = loaded[1].get("runs") if loaded is not None and isinstance(loaded[1], dict) else None
        if loaded is None or not isinstance(runs, dict) or runs.get("using") != "composite" or scope.depth >= 5:
            return
        declared = loaded[1].get("inputs")
        for name, spec in declared.items() if isinstance(declared, dict) else ():
            default = spec.get("default") if isinstance(spec, dict) else None
            inputs = {str(name): substituted(default, scope.names), **inputs}
        names = {name: value for name, value in scope.names.items() if not name.startswith("inputs.")}
        names.update({f"inputs.{name.lower()}": text if is_known(text) else UNKNOWN for name, text in inputs.items()})
        names["github.action_path"] = folder.as_posix()
        environment = {**scope.environment, "GITHUB_ACTION_PATH": folder.as_posix()}
        inside = replace(scope, names=names, environment=environment, lines=loaded[0].splitlines(), at=line, depth=scope.depth + 1)
        self.steps(runs.get("steps"), inside)

    # -- scripts --------------------------------------------------------------------------------------------------------

    def script(self, text: str, shell: _Shell, within: tuple[int, ...] = ()) -> list[Optional[str]]:
        """Run *text* in *shell*; the result is what each of its commands prints. A command of a function runs where the function is called."""
        if self.depth >= _DEEPEST:
            return [unknown("script")]
        statements = _statements(text)
        shell.functions.update(_functions(statements, shell.place))
        return self.statements([one for one in statements if not one.function], shell, within)

    def statements(self, body: Sequence[Statement], shell: _Shell, outer: tuple[int, ...]) -> list[Optional[str]]:
        around: list[tuple[int, _Shell]] = []  # the subshells that are open, each with the state it began with
        printed = []
        self.depth += 1
        for one in body:
            while around and around[-1][0] not in one.subshells:
                shell = around.pop()[1]
            for subshell in one.subshells[len(around) :]:
                around.append((subshell, shell))
                shell = shell.copy()
            printed.append(self.statement(one, shell, (*outer, *one.within)))
        self.depth -= 1
        return printed

    def statement(self, one: Statement, shell: _Shell, within: tuple[int, ...]) -> Optional[str]:
        act = _Act(shell, shell.place(one.line), within, shell.quiet or one.handled, one.heredoc)
        reader = WordReader(shell.variables, within, lambda text: self.output(text, act), shell.fixed())
        found, raw = assignments(one.words)
        if raw:
            given = {name: reader.text(value) for name, _, value in found if isinstance(value, str)}
            return self.command(reader.words(raw), act._replace(given=given))
        for name, appended, value in found:
            self.assign(name, appended, reader.text(value) if isinstance(value, str) else reader.words(value), act)
        return ""

    def assign(self, name: str, appended: bool, value: "str | list[str]", act: _Act) -> None:
        held: Value = value
        if appended:
            try:
                old = act.shell.variables.value(name, act.within)
            except KeyError:
                old = [] if isinstance(value, list) else ""
            if isinstance(value, list):
                held = [*(old if isinstance(old, list) else [old] if old else []), *value]
            else:
                held = old + value if isinstance(old, str) else None
        act.shell.variables.set(name, held, act.within[-1] if act.within else TOP_LEVEL)

    def output(self, text: str, act: _Act) -> str:
        """Run the script of a ``$(...)`` in a subshell: what it prints, or a marker."""
        inner = act.shell.copy()
        inner.place, inner.quiet = (lambda _: act.line), act.quiet
        return _joined(self.script(text, inner, act.within), text)

    # -- commands -------------------------------------------------------------------------------------------------------

    def command(self, argv: Sequence[str], act: _Act) -> Optional[str]:
        """Run one command; the result is what it prints, None when it hands on what the command in front of it prints."""
        said = act.said or tuple(argv)
        if argv[:2] == ["command", "-v"]:
            return argv[-1]
        rest, wrapped = unwrapped(argv)
        act = act._replace(given={**act.given, **wrapped}, said=said)
        if not rest:
            return ""
        name = program(rest[0])
        if rest[0] in act.shell.functions:
            return self.function(rest, act)
        if name in _BUILTINS:
            _BUILTINS[name](self, rest, act)
            return ""
        called = shell_call(rest, act.fed)
        if called is not None:
            return self.child(called, act)
        self.program(rest, act)
        return self.printed(name, rest[1:], act)

    def printed(self, name: str, args: Sequence[str], act: _Act) -> Optional[str]:
        if name in _FILTERS and not [arg for arg in _words(args) if not arg.isdigit()]:
            return None
        if name == "cat" and not args and act.fed:
            return act.fed
        if name == "git" and list(args) == ["rev-parse", "--show-toplevel"]:
            return self.repo.root.as_posix()
        text = _PRINTS[name](args, act.shell.cwd) if name in _PRINTS else "" if name in _SILENT else None
        return unknown(f"$({' '.join([name, *args])[:60]})") if text is None else text

    def function(self, argv: Sequence[str], act: _Act) -> str:
        """Run a function of the script where it is called, with ``$1`` and its like."""
        shell, called = act.shell, act.shell.functions[argv[0]]
        if self.depth >= _DEEPEST:
            return unknown(f"{argv[0]}()")
        for name, value in act.given.items():
            shell.variables.set(name, value, act.within[-1] if act.within else TOP_LEVEL)
        kept = shell.place, shell.quiet, shell.args
        shell.place, shell.quiet, shell.args = called.place, act.quiet, list(argv[1:])
        printed = self.statements(called.body, shell, act.within)
        shell.place, shell.quiet, shell.args = kept
        return _joined(printed, argv[0])

    def child(self, called: ShellCall, act: _Act) -> str:
        """Run a script that another shell gets, or that this one reads."""
        shell = act.shell if called.same_shell else act.shell.copy()
        text = called.text
        if text is None:
            path = directory(shell.cwd, called.path)
            if not self.repo.inside(path) or not path.is_file():
                return unknown(called.path)
            try:
                text = read_source(path)
            except SourceError as exc:
                self.repo.unreadable(path, exc)
                return unknown(called.path)
        for name, value in act.given.items():
            shell.variables.set(name, value)
        kept = shell.place, shell.quiet, shell.args, shell.script
        shell.place, shell.quiet = (lambda _: act.line), act.quiet
        shell.args, shell.script = (list(called.args) or shell.args) if called.same_shell else list(called.args), called.path or shell.script
        printed = self.script(text, shell, act.within)
        shell.place, shell.quiet, shell.args, shell.script = kept
        return _joined(printed, called.path or "script")

    # -- builtins -------------------------------------------------------------------------------------------------------

    def move(self, argv: Sequence[str], act: _Act) -> None:
        """``cd``, ``pushd`` and ``popd``."""
        shell, here = act.shell, act.shell.cwd
        target = next((arg for arg in argv[1:] if arg == "-" or not arg.startswith("-")), "")
        if argv[0] == "popd":
            shell.cwd = shell.folders.pop() if shell.folders else here
        elif target == "-":
            shell.cwd = shell.before or OUTSIDE
        else:
            shell.cwd = directory(here, target or "~")
        if argv[0] == "pushd":
            shell.folders.append(here)
        shell.before = here

    def shift(self, argv: Sequence[str], act: _Act) -> None:
        steps = int(argv[1]) if argv[1:] and argv[1].isdigit() else 1
        act.shell.args = act.shell.args[steps:] if act.shell.args is not None else None

    def forget(self, argv: Sequence[str], act: _Act) -> None:
        """``read NAME`` and its like set a variable to what only the running job knows, ``unset NAME`` empties it."""
        for name in _words(argv[1:]):
            act.shell.variables.set(name, "" if argv[0] == "unset" else None, act.within[-1] if act.within else TOP_LEVEL)

    # -- programs -------------------------------------------------------------------------------------------------------

    def program(self, argv: Sequence[str], act: _Act) -> None:
        start = start_of(argv, act.fed)
        if start is not None and start.kind == "module" and start.target in _AS_PROGRAMS:
            argv, start = [start.target, *start.args], None
        name, args = program(argv[0]), list(argv[1:])
        if start is not None:
            self.start(start, act)
        elif _PIP.fullmatch(name):
            self.pip(args, act)
        elif name == "uv":
            call = uv_call(argv)
            if call is not None:
                self.uv(call, act)
        elif name == "uvx" or (name == "pipx" and args[:1] == ["run"]):
            self.tool(args if name == "uvx" else args[1:], act)
        elif name in ("tox", "nox") or (name == "make" and any(re.search(r"test|check", arg) for arg in _words(args))):
            self.delegate(act)
        elif name in self.repo.scripts:
            self.start(Start("import", self.repo.scripts[name], tuple(args)), act)
        else:
            self.other_installer(name, args)

    def delegate(self, act: _Act) -> None:
        said = act.line, _shown(act.said[:3])
        if said not in self.job.delegated:
            self.job.delegated.append(said)

    def tool(self, args: Sequence[str], act: _Act) -> None:
        """A program that ``uvx`` or ``pipx run`` starts in an environment of its own."""
        rest = leading_options(args, _TOOL_VALUED)[1]
        if rest and program(rest[0]).partition("@")[0] in ("tox", "nox", "pytest"):
            self.delegate(act)
        else:
            self.job.aside(act.line, _shown(act.said), "it runs in an environment of its own")

    def pip(self, args: Sequence[str], act: _Act) -> None:
        rest = leading_options(args, _PIP_VALUED)[1]
        if rest[:1] == ["install"]:
            Installer(self.repo, self.provided, act.shell.cwd).run(rest[1:])
        elif rest[:1] == ["uninstall"]:
            pip_uninstall(self.provided, rest[1:])

    def other_installer(self, name: str, args: Sequence[str]) -> None:
        words = _words(args)
        for tool, sub in _UNKNOWN_INSTALLERS:
            if name == tool and (not sub or words[:1] == [sub]):
                self.provided.unresolved.append(f"`{shown(' '.join([name, *args[:2]]))}` installs through {tool}, which this check does not read")
        if name == "xargs" and any(_PIP.fullmatch(program(word)) for word in words):
            self.provided.unresolved.append("`xargs pip` installs what another command prints")

    def uv(self, call: UvCall, act: _Act) -> None:
        cwd = act.shell.cwd
        asked = call.values("--python", "-p")
        if call.sub == "run":
            self.uv_run(call, act)
        elif call.sub in ("sync", "venv"):
            self.python = python_version(asked[-1]) if asked else self.python
            if call.sub == "sync":
                sync(self.repo, self.provided, call, cwd, exact=not call.has("--inexact"))
        elif call.sub == "export":
            lock(self.repo, self.provided, cwd, "uv export")
        elif call.sub == "tool run":
            self.tool(call.rest, act)
        else:
            self.uv_installs(call, working_directory(call, cwd))

    def uv_installs(self, call: UvCall, cwd: Path) -> None:
        installer = Installer(self.repo, self.provided, cwd)
        if call.sub == "pip install":
            installer.run(call.rest)
        elif call.sub == "pip sync":
            self.provided.dists.clear()
            for path in leading_options(call.rest, _PIP_VALUED)[1]:
                installer.option("-r", path, cwd, 0)
        elif call.sub == "pip uninstall":
            pip_uninstall(self.provided, call.rest)
        elif call.sub == "add":
            installer.run([word for name, value in call.options for word in ((name, value) if value else (name,))] + list(call.rest))
        elif call.sub == "remove":
            for name in call.rest:
                self.provided.remove(name)

    def uv_run(self, call: UvCall, act: _Act) -> None:
        """What ``uv run`` starts finds the project's environment, and what is asked for beside it."""
        cwd = working_directory(call, act.shell.cwd)
        is_script = call.rest and not call.has("-m", "--module") and (call.rest[0].endswith(".py") or call.has("-s", "--script"))
        own = own_environment(cwd / call.rest[0]) if is_script else None
        if own is not None:
            self.job.aside(act.line, _shown(act.said), own)
            return
        syncs = act.variable("UV_NO_SYNC") in (None, "", "0", "false")
        kept, found = self.provided, run_environment(self.repo, self.provided, call, act.shell.cwd, syncs=syncs)
        python, asked = self.python, [*call.values("--python", "-p"), *filter(None, [act.variable("UV_PYTHON")])]
        shell = act.shell.copy()
        shell.cwd = cwd
        self.provided, self.python = found, python_version(asked[0]) if asked else python
        if call.rest:
            self.command(uv_run_command(call), act._replace(shell=shell))
        self.provided, self.python = kept if call.has(*_APART) else self.provided, python

    def start(self, start: Start, act: _Act) -> None:
        """Record a start of Python code, and a pytest run that it starts by itself."""
        if start.kind == "script" and program(start.target) == "setup.py" and start.args[:1] in (("install",), ("develop",)):
            self.provided.unresolved.append("`python setup.py install` is not read")
            return
        environment = tuple((name, value) for name in _PASSED_ON for value in [act.variable(name)] if value)
        command = f"{_shown(act.said[:2])} ..." if start.kind == "code" else _shown(act.said)
        started = Started(act.line, start, command, act.shell.cwd, self.provided.copy(), self.python, self.system, environment, act.quiet)
        if started not in self.job.starts:
            self.job.starts.append(started)
        inner = _PYTEST_IN_CODE.search(start.target) if start.kind == "code" else None
        if inner is not None:
            args = re.findall(r"""["']([^"'\n]*)["']""", inner["args"]) + ([unknown("argument")] if inner["more"] else [])
            self.start(Start("pytest", "", tuple(args)), act)


_BUILTINS: dict[str, Callable[[_Walk, Sequence[str], _Act], None]] = {
    "cd": _Walk.move,
    "pushd": _Walk.move,
    "popd": _Walk.move,
    "shift": _Walk.shift,
    "read": _Walk.forget,
    "mapfile": _Walk.forget,
    "readarray": _Walk.forget,
    "unset": _Walk.forget,
}


def _is_quiet(key: str) -> bool:
    return key.split("/", 1)[0] in _QUIET_ACTIONS or any(key.startswith(quiet) for quiet in _QUIET_ACTIONS if "/" in quiet)


# --------------------------------------------------------------------------------------------------------------------
# the workflows of a repository


def read_yaml(repo: Repo, path: Path) -> Optional[tuple[str, Any]]:
    """``(text, data)``, or None after recording the file as unreadable."""
    try:
        return load_yaml(path)
    except SourceError as exc:
        repo.unreadable(path, exc)
    except yaml.YAMLError as exc:
        repo.problems.append(Finding(repo.rel(path), yaml_problem(exc)[0], RULE_UNPARSED, yaml_problem(exc)[1]))
    return None


def _default(blocks: Sequence[Any], key: str) -> str:
    """``defaults.run.<key>`` of the first of *blocks* that sets it."""
    for block in blocks:
        defaults = block.get("defaults")
        run = defaults.get("run") if isinstance(defaults, dict) else None
        if isinstance(run, dict) and run.get(key):
            return str(run[key])
    return ""


def _workflow_jobs(repo: Repo, path: Path) -> Optional[list[Job]]:
    """The jobs of one workflow file, None when it cannot be read."""
    loaded = read_yaml(repo, path)
    if loaded is None:
        return None
    text, data = loaded
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        repo.problems.append(Finding(repo.rel(path), 1, RULE_UNPARSED, "unparsable: no `jobs:` mapping"))
        return None
    names = {"github.workspace": repo.root.as_posix()}
    shared = _Scope(names, _environment(data.get("env"), names), text.splitlines())
    jobs = []
    for name, block in data["jobs"].items():
        if isinstance(block, dict):
            job = Job(repo.rel(path), str(name))
            _walk_job(repo, job, block, replace(shared, workdir=_default([block, data], "working-directory"), shell=_default([block, data], "shell")))
            jobs.append(job)
    return jobs


def _walk_job(repo: Repo, job: Job, block: Mapping[str, Any], scope: _Scope) -> None:
    line = getattr(block, "line", 1)
    if "uses" in block:
        if not str(block["uses"]).startswith("./"):  # a workflow of this repository is read as a file of its own
            job.aside(line, f"uses: {block['uses']}", "its steps stand in a workflow of another repository")
        return
    if "if" in block and truth(condition(block["if"], scope.names)) is False:
        job.aside(line, f"if: {block['if']}", "the job never runs")
        return
    for matrix in matrix_contexts(block, scope.names):
        system = runner_system(block, matrix)
        names = {**scope.names, **matrix, **({"runner.os": RUNNER_NAMES[system]} if system else {})}
        environment = {**scope.environment, **_environment(block.get("env"), names)}
        inside = replace(scope, names=names, environment=environment)
        _Walk(repo, job, system).steps(block.get("steps"), replace(inside, names=inside.names_with(environment)))


def read_jobs(repo: Repo, exclude: Sequence[str] = ()) -> tuple[list[Job], int]:
    """Every job of every workflow whose path holds none of *exclude*, and the number of files read. What cannot be read goes to ``repo.problems``.

    The gates of one pass share the jobs, which none of them may change."""
    if not in_step():
        return _read_jobs(repo, exclude)

    def read_once() -> tuple[tuple[Job, ...], int, tuple[Finding, ...]]:
        own = Repo(repo.root)
        jobs, read = _read_jobs(own, exclude)
        return tuple(jobs), read, tuple(own.problems)

    jobs, read, problems = once_in_step(("read_jobs", str(repo.root), tuple(exclude)), read_once)
    repo.problems += problems
    return list(jobs), read


def _read_jobs(repo: Repo, exclude: Sequence[str]) -> tuple[list[Job], int]:
    jobs: list[Job] = []
    read = 0
    for path in workflow_files(repo.root / ".github" / "workflows"):
        if any(fragment in repo.rel(path) for fragment in exclude):
            continue
        found = _workflow_jobs(repo, path)
        if found is not None:
            read += 1
            jobs.extend(found)
    return jobs, read
