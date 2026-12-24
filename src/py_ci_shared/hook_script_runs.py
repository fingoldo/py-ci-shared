"""What a push checks, the release checks too, and nothing twice: read from what the scripts start, not from their text.

:func:`recorded_commands` copies the named folders of a repository into a folder of its own, puts stand-ins for the tools first on ``PATH`` (``flutter``,
``dart``, ``python``, ``ruff``, ...), runs a script there and returns the commands it started. The stand-ins write down their arguments and end with 0, so a
script of many minutes takes seconds and starts no tool.

:func:`assert_release_covers_push` runs the pre-push hook and the release script and expects:

* every command of the push is in the release, with the same options and the same paths or more, and with no option that weakens it
  (``--no-fatal-infos``, ``--exclude-tags``, ...) which the push does not have;
* within one run, no test file is started twice with the same options. A folder counts for every test file under it.

A command that decides only whether another one is needed is named in *not_checks*.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404 - runs the scripts of the repository under test
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple, Optional, Union

from .guard_population import _bash

__all__ = ["Command", "assert_release_covers_push", "commands_run_twice", "recorded_commands", "uncovered_commands"]

STAND_INS = ("flutter", "dart", "python", "python3", "ruff", "mypy", "pytest", "detect-secrets-hook", "npx", "npm", "docker", "curl", "psql")
_NOT_COUNTED = re.compile(r"^(?:-r|--reporter|-j|--concurrency|-q|-v|--no-pub|--verbose|--quiet|--color|--no-color)(?:=|$)")
_WITH_A_VALUE = frozenset(
    {"-r", "--reporter", "-j", "--concurrency", "--exclude-tags", "-x", "--tags", "-t", "--platform", "-p", "--name", "--plain-name", "-m", "-k"}
)
_WEAKER = re.compile(r"^(?:--no-fatal-(?:infos|warnings)|--exclude-tags|-x|--exit-zero|--ignore|--deselect|--plain-name|--name|-k)(?:=|$)")
_ONLY_PATHS = frozenset({"pytest", "mypy", "detect-secrets-hook"})
_SEPARATOR = "\x1f"


class Command(NamedTuple):
    """One started command: the tool, its options as given (without those that change only the output) and its other arguments."""

    tool: str
    options: tuple[str, ...]
    arguments: tuple[str, ...]

    def __str__(self) -> str:
        return " ".join((self.tool, *self.arguments, *self.options))


def _command(tool: str, words: Sequence[str]) -> Command:
    options, arguments, i = [], [], 0
    while i < len(words):
        word = words[i]
        i += 1
        if not word.startswith("-") or word == "-":
            arguments.append(word.replace("\\", "/").rstrip("/"))
            continue
        # `-x tag` of `flutter test` takes a value and `-x` of pytest does not: a word that names a path of the tree is no value.
        value = f"={words[i]}" if word in _WITH_A_VALUE and i < len(words) else ""
        i += bool(value)
        if not _NOT_COUNTED.match(word):
            options.append(word + value)
    return Command(tool, tuple(sorted(options)), tuple(arguments))


def _copy(repo: Path, folder: Path, paths: Iterable[str]) -> None:
    for rel in paths:
        source, target = repo / rel, folder / rel
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        elif source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        else:
            raise AssertionError(f"{rel} is not in {repo}: name what the scripts read")


def recorded_commands(
    repo: Union[str, Path],
    script: str,
    folder: Union[str, Path],
    *,
    paths: Iterable[str],
    arguments: Sequence[str] = (),
    stdin: str = "",
    env: Optional[Mapping[str, str]] = None,
    stand_ins: Optional[Mapping[str, str]] = None,
    timeout: float = 300,
) -> list[Command]:
    """The commands that *script* starts in a copy of *paths* of *repo* under the empty *folder*.

    *stand_ins* adds tools, or gives one a body of shell lines: ``{"dart": "echo 'Dart 3'"}``. A script that does not end with 0 fails here, because its
    list of commands is then not whole.
    """
    work, tools, log = Path(folder) / "repo", Path(folder) / "tools", Path(folder) / "commands.log"
    _copy(Path(repo), work, [*paths, script])
    tools.mkdir(parents=True)
    log.write_bytes(b"")
    for name, body in {**dict.fromkeys(STAND_INS, ""), **(stand_ins or {})}.items():
        text = f'#!/bin/sh\n{{ printf %s "{name}"; for a in "$@"; do printf "\\037%s" "$a"; done; printf "\\n"; }} >> "$RECORDED_COMMANDS"\n{body}\n'
        (tools / name).write_bytes(text.encode("utf-8"))
        (tools / name).chmod(0o755)
    clean = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    clean.update(env or {}, RECORDED_COMMANDS=log.as_posix())
    bash = _bash()
    git = ["git", "-c", "user.name=a", "-c", "user.email=a@example.com", "-c", "core.autocrlf=false", "-c", "core.hooksPath=/dev/null"]
    for step in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "copy"]):
        subprocess.run([*git, *step], cwd=work, env=clean, check=True, capture_output=True)  # nosec B603 - a fixed command
    start = 'PATH="$(cd "$1" && pwd):$PATH"; export PATH; shift; exec bash "$@"'
    done = subprocess.run(  # nosec B603 - the script of the repository under test
        [bash, "-c", start, "bash", tools.as_posix(), script, *arguments],
        cwd=work,
        env=clean,
        input=stdin.encode("utf-8"),
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if done.returncode:
        said = (done.stdout + done.stderr).decode("utf-8", "replace")[-1500:]
        raise AssertionError(f"{script} ended with {done.returncode} although every tool ended with 0:\n{said}")
    commands = []
    for line in log.read_text(encoding="utf-8").splitlines():
        tool, *words = line.split(_SEPARATOR)
        commands.append(_command(tool, words))
    return commands


def _under(path: str, folders: Iterable[str]) -> bool:
    return any(path == folder or folder == "." or path.startswith(folder + "/") for folder in folders)


def _covers(release: Command, push: Command) -> bool:
    # The first argument is the subcommand or the script, but for tools that take only paths.
    named = 0 if push.tool in _ONLY_PATHS else 1
    if release.tool != push.tool or release.arguments[:named] != push.arguments[:named]:
        return False
    if any(_WEAKER.match(option) and option not in push.options for option in release.options):
        return False
    if any(option not in release.options and not _WEAKER.match(option) for option in push.options):
        return False
    everything = push.tool in ("flutter", "dart", "pytest") and len(release.arguments) <= named
    return everything or all(_under(path, release.arguments[named:]) for path in push.arguments[named:])


def uncovered_commands(push: Iterable[Command], release: Sequence[Command], *, not_checks: Iterable[str] = ()) -> list[Command]:
    """The commands of *push* that *release* does not run, or runs weaker. A command that contains a text of *not_checks* is left out."""
    skipped = tuple(not_checks)
    return [c for c in dict.fromkeys(push) if not any(text in str(c) for text in skipped) and not any(_covers(r, c) for r in release)]


def _test_paths(command: Command) -> Optional[list[str]]:
    if command.tool in ("flutter", "dart") and command.arguments[:1] == ("test",):
        return list(command.arguments[1:]) or ["test"]
    if command.tool == "pytest" or (command.tool.startswith("python") and "-m=pytest" in command.options):
        return list(command.arguments) or ["."]
    return None


def commands_run_twice(commands: Iterable[Command], test_files: Iterable[str]) -> list[str]:
    """Every file of *test_files* (paths relative to the repository) that *commands* start more than once with the same options."""
    files, seen, twice = list(test_files), set(), {}
    for command in commands:
        paths = _test_paths(command)
        for file in files if paths is not None else ():
            if _under(file, paths or ()):
                run = (command.tool, command.options, file)
                if run in seen:
                    twice[file] = str(command)
                seen.add(run)
    return [f"{file} is run again by `{command[:120]}`" for file, command in twice.items()]


def assert_release_covers_push(push: Sequence[Command], release: Sequence[Command], *, test_files: Iterable[str] = (), not_checks: Iterable[str] = ()) -> None:
    """Fail when a release passes with less than a push, when one of them runs a test file twice, and when one started nothing."""
    if not push or not release:
        raise AssertionError(f"nothing was compared: the push started {len(push)} commands and the release {len(release)}")
    files = list(test_files)
    problems = [f"the release does not run `{command}`" for command in uncovered_commands(push, release, not_checks=not_checks)]
    problems += [f"push: {line}" for line in commands_run_twice(push, files)] + [f"release: {line}" for line in commands_run_twice(release, files)]
    if problems:
        raise AssertionError(f"the scripts before a push and before a release disagree ({len(problems)}):\n  " + "\n  ".join(problems[:50]))
