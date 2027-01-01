"""Which files a pytest command line loads: its configuration, the test files that it collects and the conftests on the way, as pytest decides it.

pytest itself is not started. Read are the command line, ``PYTEST_ADDOPTS``, the configuration file that pytest picks (``testpaths``, ``addopts``,
``python_files``, ``norecursedirs``, ``pythonpath``) and what a conftest leaves out (``collect_ignore``). What cannot be told is named in
:attr:`Collection.unread`: a path that only the running job knows, a module name behind ``--pyargs``, a conftest that decides by a function.
"""

from __future__ import annotations

import configparser
import fnmatch
import functools
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Optional

from ._ci_install_parts import RULE_UNPARSED, Repo, table
from ._core import Finding, SourceError, read_source, relative_posix
from ._core.corpus import iter_files
from ._core.folders import Listing
from ._core.shared_helpers import shell_tokens
from ._import_guards import DEAD, LEAVES_OUT, Env, ModuleReader, plugin_module
from ._shell_words import is_known, shown


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


#: Options of pytest and of its common plugins that take the next word as their value.
_VALUED = _names(
    "-k -m -n -p -c -o -W -r --tb --maxfail --capture --color --code-highlight --verbosity --show-capture --pdbcls --lfnf --last-failed-no-failures"
    " --durations --durations-min --pastebin --junitxml --junit-xml --junitprefix --junit-prefix --pythonwarnings --ignore --ignore-glob --deselect"
    " --confcutdir --import-mode --doctest-report --doctest-glob --config-file --rootdir --basetemp --override-ini --assert --log-level --log-format"
    " --log-date-format --log-cli-level --log-cli-format --log-cli-date-format --log-file --log-file-mode --log-file-level --log-file-format"
    " --log-file-date-format --log-auto-indent --log-disable --cov-report --cov-config --cov-fail-under --cov-context --cov-precision --numprocesses"
    " --maxprocesses --max-worker-restart --dist --tx --px --rsyncdir --rsyncignore --testrunuid --timeout --timeout-method --session-timeout --reruns"
    " --reruns-delay --only-rerun --rerun-except --splits --group --splitting-algorithm --durations-path --randomly-seed --random-order-bucket"
    " --random-order-seed --benchmark-json --benchmark-save --benchmark-storage --benchmark-columns --benchmark-sort --benchmark-group-by"
    " --benchmark-min-rounds --benchmark-min-time --benchmark-max-time --benchmark-warmup-iterations --benchmark-histogram --html --css --asyncio-mode"
    " --hypothesis-profile --hypothesis-seed --hypothesis-verbosity --shard-id --num-shards --count --repeat-scope --alluredir --json-report-file"
    " --browser --base-url --report-log --md-report-output"
)
#: Options whose value may be left out: the next word is taken when it is no option.
_OPTIONAL = _names("--cov --debug --cache-show --benchmark-compare --benchmark-compare-fail --benchmark-cprofile")
#: The options that :meth:`PytestReader.collection` asks about. Any other one, such as the number of a shard, changes nothing in what is loaded.
_CHOOSING = ("--confcutdir", "--doctest-modules", "--ignore", "--ignore-glob", "--noconftest", "--pyargs", "-p")
_CONFIGURATIONS = ("pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")
_ALWAYS_COUNT = _names("pytest.toml .pytest.toml pytest.ini .pytest.ini")  # an empty one makes its folder the root
_NOT_ENTERED = "*.egg .* _darcs build CVS dist node_modules venv {arch}"
_TEST_FILES = "test_*.py *_test.py"


# --------------------------------------------------------------------------------------------------------------------
# the command line


@dataclass
class Arguments:
    """A pytest command line."""

    words: list[tuple[str, bool]] = field(default_factory=list)  # paths and node ids, each with "it may be the value of an option that is not known here"
    options: dict[str, list[str]] = field(default_factory=dict)

    def values(self, *names: str) -> list[str]:
        return [value for name in names for value in self.options.get(name, [])]

    def last(self, *names: str) -> str:
        return next(reversed(self.values(*names)), "")

    def has(self, name: str) -> bool:
        return name in self.options


def read_arguments(args: Sequence[str]) -> Arguments:
    found = Arguments()
    rest = list(args)
    doubtful = False
    while rest:
        arg = rest.pop(0)
        if arg == "--":
            found.words += [(word, False) for word in rest]
            break
        if not arg.startswith("-") or arg == "-":
            found.words.append((arg, doubtful))
            doubtful = False
        else:
            doubtful = _option(arg, rest, found)
    return found


def _option(arg: str, rest: list[str], found: Arguments) -> bool:
    """Read one option, taking its value from *rest*; True when it is one that this reader does not know."""
    name, given, value = arg.partition("=") if arg.startswith("--") else (arg, "", "")
    if arg.startswith("--"):
        takes = bool(rest) and (name in _VALUED or (name in _OPTIONAL and not rest[0].startswith("-")))
        found.options.setdefault(name, []).append(rest.pop(0) if takes and not given else value)
        return not given and name not in _VALUED | _OPTIONAL
    for at, letter in enumerate(arg[1:], 2):  # -xvs, -n4, -k expression
        if f"-{letter}" in _VALUED:
            found.options.setdefault(f"-{letter}", []).append(arg[at:].removeprefix("=") or (rest.pop(0) if rest else ""))
            break
        found.options.setdefault(f"-{letter}", []).append("")
    return False


# --------------------------------------------------------------------------------------------------------------------
# the configuration


@dataclass(frozen=True)
class Settings:
    """What pytest finds in its configuration file."""

    rootdir: Path
    folder: Path  # of the configuration file: its paths start there, and no conftest above it is loaded
    values: Mapping[str, Any]

    def words(self, name: str, default: str = "") -> list[str]:
        value = self.values.get(name, default)
        return [str(item) for item in value] if isinstance(value, list) else shell_tokens(str(value))


def _posix(path: Path) -> str:
    return Path(os.path.normpath(path)).as_posix()


@functools.lru_cache(maxsize=512)
def _pattern(patterns: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile("|".join(fnmatch.translate(pattern) for pattern in patterns) or r"(?!)")


_NOTHING = _pattern(())  # the pattern that nothing matches


class _Patterns:
    """``python_files`` and ``norecursedirs``: a pattern with a slash is held against the whole path, any other one against the name."""

    def __init__(self, patterns: Iterable[str]) -> None:
        given = [pattern.replace("\\", "/") for pattern in patterns]
        self._names = _pattern(tuple(pattern for pattern in given if "/" not in pattern))
        self._paths = _pattern(tuple(f"*/{pattern}" for pattern in given if "/" in pattern))

    def match(self, path: str) -> bool:
        return bool(self._names.match(path.rpartition("/")[2]) or self._paths.match("/" + path))


# --------------------------------------------------------------------------------------------------------------------
# what is collected


@dataclass
class Collection:
    """What one pytest command line loads."""

    files: list[Path] = field(default_factory=list)  # the test files, and with --doctest-modules every module
    conftests: list[Path] = field(default_factory=list)
    plugins: list[str] = field(default_factory=list)  # the modules that ``-p`` names
    paths: list[Path] = field(default_factory=list)  # that the ``pythonpath`` setting puts on sys.path
    unread: list[str] = field(default_factory=list)  # what it loads besides, as far as can be told


@dataclass
class _Walk:
    """What one run enters and collects, by the rules of pytest's own ``pytest_ignore_collect``. Paths are relative to the repository, "" is its root."""

    targets: Sequence[str]
    not_entered: _Patterns  # ``norecursedirs``
    ignored: frozenset[str]
    ignored_globs: tuple[str, ...]
    is_environment: Callable[[str], bool]  # is a folder a virtual environment
    left_out: dict[str, dict[str, Optional[set[str]]]] = field(default_factory=lambda: {name: {} for name in LEAVES_OUT})  # by the folder of the conftest
    deciding: list[str] = field(default_factory=list)  # folders of the conftests with a ``pytest_ignore_collect``
    entered: dict[str, bool] = field(default_factory=dict)
    _ignored_in: frozenset[str] = frozenset()  # the folders of *ignored*
    _last: Optional[tuple[tuple[str, tuple[int, ...]], tuple[set[str], re.Pattern[str], bool]]] = None

    def __post_init__(self) -> None:
        self._ignored_in = frozenset(path.rpartition("/")[0] for path in self.ignored)

    def enters(self, folder: str) -> bool:
        """A folder that is given, or that leads to a given path, is entered whatever says otherwise."""
        if folder in self.targets:
            return True
        if not folder:
            return False
        if folder not in self.entered:
            wanted = any(_is_under(target, folder) for target in self.targets)
            self.entered[folder] = self.enters(folder.rpartition("/")[0]) and (wanted or not self._skips_folder(folder))
        return self.entered[folder]

    def _skips_folder(self, folder: str) -> bool:
        return self.leaves_out(folder) is True or self.not_entered.match(folder) or self.is_environment(folder)

    def leaves_out(self, path: str) -> Optional[bool]:
        """Is a file or folder that is not given left out? None when only the running program knows."""
        if path in self.ignored or _pattern(self.ignored_globs).match(path):
            return True
        names, globs, told = self._left_out_in(path.rpartition("/")[0])
        if path in names or globs.match(path):
            return True
        return None if not told or any(_is_under(path, folder) for folder in self.deciding) else False

    def not_left_out(self, folder: str, paths: Sequence[str]) -> Sequence[str]:
        """Those of *paths*, which are files in *folder*, that :meth:`leaves_out` denies: in most folders nothing asks about a file at all."""
        names, globs, told = self._left_out_in(folder) if paths else (set(), _NOTHING, True)
        if not (folder in self._ignored_in or self.ignored_globs or names or self.deciding) and told and globs is _NOTHING:
            return paths
        return [path for path in paths if self.leaves_out(path) is False]

    def _left_out_in(self, folder: str) -> tuple[set[str], re.Pattern[str], bool]:
        """What the conftests above the files of *folder* leave out, and whether they tell it. Kept for the folder that was asked about last: its files come
        one after the other, once its own conftest has been read."""
        given = tuple(map(len, self.left_out.values()))
        if self._last is None or self._last[0] != (folder, given):
            names, globs = (self._nearest(name, folder) for name in LEAVES_OUT)
            self._last = (folder, given), (names or set(), _pattern(tuple(sorted(globs or ()))), names is not None and globs is not None)
        return self._last[1]

    def _nearest(self, name: str, folder: str) -> Optional[set[str]]:
        """What the conftest nearest to *folder* that sets *name* leaves out: pytest looks at no other one."""
        given = self.left_out[name]
        while folder not in given:
            if not folder:
                return set()
            folder = folder.rpartition("/")[0]
        return given[folder]


class PytestReader:
    """Tells for the command lines of one repository what they load. *conftest* reads a conftest, None when that is not possible."""

    def __init__(self, repo: Repo, conftest: Callable[[Path], Optional[ModuleReader]]) -> None:
        self.repo = repo
        self._conftest = conftest
        self._read: dict[Path, Optional[dict[str, Any]]] = {}
        self._listing = Listing()
        self._collections: "dict[tuple[Any, ...], Collection]" = {}
        self._collects: "dict[tuple[str, tuple[str, ...], bool], list[str]]" = {}
        self._absolute: dict[str, Path] = {}  # one object per file for every command line: a new Path is hashed and compared part by part

    @functools.cached_property
    def _python_files(self) -> dict[str, list[str]]:
        """The Python files of the repository by their folder, as paths relative to it."""
        found: dict[str, list[str]] = {}
        root = os.path.join(self.repo.root, "")
        for path in iter_files(self.repo.root, ("*.py",)):
            name = os.fspath(path)
            relative = name[len(root) :].replace(os.sep, "/") if name.startswith(root) else relative_posix(path, self.repo.root)
            found.setdefault(relative.rpartition("/")[0], []).append(relative)
        return found

    def _relative(self, path: Path) -> str:
        """*path* as the paths of :attr:`_python_files` are written, "" for the root of the repository."""
        name = os.path.relpath(path, self.repo.root).replace("\\", "/")
        return "" if name == "." else name

    # -- the configuration ----------------------------------------------------------------------------------------------

    def settings(self, cwd: Path, arguments: Arguments) -> Settings:
        """The configuration that pytest picks when it is started in *cwd*."""
        rootdir = arguments.last("--rootdir")
        named = arguments.last("-c", "--config-file")
        if named and is_known(named):
            path = Path(os.path.normpath(cwd / named))
            found = Settings(path.parent, path.parent, self._configured(path) or {})
        else:
            found = self._nearest(cwd, [cwd / word.split("::")[0] for word, _ in arguments.words if is_known(word)])
        overridden = [value.partition("=") for value in arguments.values("-o", "--override-ini")]
        values = {**found.values, **{name.strip(): value for name, _, value in overridden}}
        return Settings(Path(os.path.normpath(cwd / rootdir)) if rootdir and is_known(rootdir) else found.rootdir, found.folder, values)

    def _nearest(self, cwd: Path, targets: Sequence[Path]) -> Settings:
        folders = [target if target.is_dir() else target.parent for target in targets if target.exists() and self.repo.inside(target)]
        start = Path(os.path.commonpath([_posix(folder) for folder in folders])) if folders else cwd
        levels = list(self.repo.upwards(start)) if self.repo.inside(start) else [cwd]
        for folder in levels:
            for name in _CONFIGURATIONS:
                values = self._configured(folder / name)
                if values is not None:
                    return Settings(folder, folder, values)
        root = next((folder for name in ("pyproject.toml", "setup.py") for folder in levels if (folder / name).is_file()), None)
        root = root or (Path(os.path.commonpath([_posix(cwd), _posix(start)])) if self.repo.inside(cwd) else cwd)
        return Settings(root, root, {})

    def _configured(self, path: Path) -> Optional[dict[str, Any]]:
        """The settings for pytest in a configuration file, None when it has none."""
        if path not in self._read:
            self._read[path] = (self._toml(path) if path.suffix == ".toml" else self._ini(path)) if path.is_file() else None
        return self._read[path]

    def _toml(self, path: Path) -> Optional[dict[str, Any]]:
        data = self.repo.toml(path)
        if path.name != "pyproject.toml":
            return table(data, "pytest")
        settings = table(data, "tool", "pytest")
        return table(settings, "ini_options") if "ini_options" in settings else settings or None

    def _ini(self, path: Path) -> Optional[dict[str, Any]]:
        parser = configparser.ConfigParser(interpolation=None)
        section = "tool:pytest" if path.suffix == ".cfg" else "pytest"
        try:
            parser.read_string(read_source(path))
        except (configparser.Error, SourceError) as exc:  # a finding, not a silent "no testpaths"
            self.repo.problems.append(Finding(self.repo.rel(path), 1, RULE_UNPARSED, f"unparsable: {type(exc).__name__}: {exc}"))
        if parser.has_section(section):
            return dict(parser.items(section))
        return {} if path.name in _ALWAYS_COUNT else None

    # -- the collection -------------------------------------------------------------------------------------------------

    def collection(self, cwd: Path, args: Sequence[str], addopts: str, env: Env) -> Collection:
        """What ``pytest *args`` loads when it is started in *cwd* with *addopts* in ``PYTEST_ADDOPTS``; the same object for commands that differ in nothing that counts."""
        given = [*(shell_tokens(addopts) if is_known(addopts) else []), *args]
        settings = self.settings(cwd, read_arguments(given))
        arguments = read_arguments([*settings.words("addopts"), *given])
        overridden = tuple(arguments.values("-o", "--override-ini"))  # with the folder they tell the settings
        options = tuple((name, tuple(arguments.options[name])) for name in _CHOOSING if arguments.has(name))
        key = cwd, settings.rootdir, settings.folder, tuple(arguments.words), overridden, arguments.last("-c", "--config-file"), options, env
        if key not in self._collections:
            self._collections[key] = self._collection(cwd, settings, arguments, env)
        return self._collections[key]

    def _collection(self, cwd: Path, settings: Settings, arguments: Arguments, env: Env) -> Collection:
        found = Collection(plugins=[plugin_module(name) for name in arguments.values("-p") if name and not name.startswith("no:") and is_known(name)])
        found.paths = [Path(os.path.normpath(settings.folder / name)) for name in settings.words("pythonpath")]
        if not self.repo.inside(cwd):
            found.unread.append("it runs in a folder outside the checkout")
            return found
        targets = self._targets(cwd, settings, arguments, found)
        cut = arguments.last("--confcutdir")
        highest = self._relative(cwd / cut if cut and is_known(cut) else settings.folder)
        # When only the running job knows the paths, it still loads the conftests that pytest loads for whatever is started here.
        first = self._first(targets or self._configured_targets(cwd, settings), highest)
        # What a given folder holds is no path of its own.
        given = [target for target in dict.fromkeys(targets) if not any(_is_above(other, target) for other in targets)]
        self._walk(_Walk(given, *self._not_wanted(cwd, settings, arguments), self._is_environment), first, settings, arguments, env, found)
        return found

    def _walk(self, walk: _Walk, first: frozenset[str], settings: Settings, arguments: Arguments, env: Env, found: Collection) -> None:
        """Go through the folders from the top, so that a conftest is read before what it leaves out is asked for."""
        wanted = tuple(settings.words("python_files", _TEST_FILES))
        doctests = arguments.has("--doctest-modules")
        files = {target for target in walk.targets if target.endswith(".py")}
        for folder in sorted(self._python_files):
            entered = walk.enters(folder)
            conftest = _joined(folder, "conftest.py")
            if (entered or folder in first) and conftest in self._python_files[folder] and not arguments.has("--noconftest"):
                found.conftests.append(self.repo.root / conftest)
                self._read_conftest(conftest, folder, walk, env, found)
                if folder not in first and self._ends_early(conftest, env):
                    walk.entered[folder] = entered = False  # nor what lies below it
            if entered:
                files.update(walk.not_left_out(folder, self._collected(folder, wanted, doctests)))
        found.files = [self._absolute.get(path) or self._absolute.setdefault(path, self.repo.root / path) for path in sorted(files) if path.rpartition("/")[2] != "conftest.py"]

    def _collected(self, folder: str, wanted: "tuple[str, ...]", doctests: bool) -> list[str]:
        """The files in *folder* that a run which enters it collects, before a conftest or an option leaves some out."""
        key = folder, wanted, doctests
        if key not in self._collects:
            patterns = _Patterns(wanted)
            self._collects[key] = [path for path in self._python_files[folder] if _is_collected(path, patterns, doctests)]
        return self._collects[key]

    def _targets(self, cwd: Path, settings: Settings, arguments: Arguments, found: Collection) -> list[str]:
        """The files and folders that the command line names, or that the configuration names for one that names none."""
        targets: list[str] = []
        for word, doubtful in arguments.words:
            name = word.split("::")[0]
            hits = [hit for hit in _existing(cwd, name) if self.repo.inside(hit)] if is_known(name) and not arguments.has("--pyargs") else []
            targets += [self._relative(hit) for hit in hits]
            if arguments.has("--pyargs"):
                found.unread.append(f"{shown(word)}: a module name (--pyargs)")
            elif not is_known(name):
                found.unread.append(f"{shown(word)}: a path that only the running job knows")
            elif not hits and not doubtful:
                found.unread.append(f"{word}: no such path in the repository")
        return targets if targets or found.unread else self._configured_targets(cwd, settings)

    def _configured_targets(self, cwd: Path, settings: Settings) -> list[str]:
        """``testpaths`` for a run that starts in the root folder, else the folder it starts in."""
        started = os.path.normpath(cwd) == os.path.normpath(settings.rootdir)
        configured = [hit for name in settings.words("testpaths") for hit in _existing(cwd, name)] if started else []
        return [self._relative(path) for path in configured or [cwd]]

    def _not_wanted(self, cwd: Path, settings: Settings, arguments: Arguments) -> tuple[_Patterns, frozenset[str], tuple[str, ...]]:
        """``norecursedirs``, ``--ignore`` and ``--ignore-glob``."""
        ignored, globs = ([self._relative(cwd / name) for name in arguments.values(option) if is_known(name)] for option in ("--ignore", "--ignore-glob"))
        return _Patterns(settings.words("norecursedirs", _NOT_ENTERED)), frozenset(ignored), tuple(globs)

    def _is_environment(self, folder: str) -> bool:
        return self._listing.kind(os.path.join(self.repo.root, folder, "pyvenv.cfg")) == "file"

    def _first(self, targets: Sequence[str], highest: str) -> frozenset[str]:
        """The folders whose conftests are loaded at the start: that of each target, those above it up to *highest*, and ``test*`` directly below it."""
        near = {target.rpartition("/")[0] if target.endswith(".py") else target for target in targets}
        below = {folder for folder in self._python_files if folder.rpartition("/")[2].startswith("test") and folder.rpartition("/")[0] in near and folder}
        above = {"" if str(one) == "." else str(one) for folder in near for one in (PurePosixPath(folder), *PurePosixPath(folder).parents)}
        return frozenset(folder for folder in above | below if not _is_above(folder, highest))

    def _read_conftest(self, path: str, folder: str, walk: _Walk, env: Env, found: Collection) -> None:
        """Note what a conftest leaves out with ``collect_ignore``, ``collect_ignore_glob`` and ``pytest_ignore_collect``."""
        reader = self._conftest(self.repo.root / path)
        if reader is None:
            return
        for name, texts, when in reader.left_out:
            if when(env) == DEAD:
                continue
            held = walk.left_out[name].setdefault(folder, set())
            if texts is None:
                walk.left_out[name][folder] = None
                self._undecided(f"{path} computes {name}", folder, found)
            elif held is not None:
                held.update(self._relative(self.repo.root / folder / text) for text in texts)
        if "pytest_ignore_collect" in reader.functions:
            walk.deciding.append(folder)
            self._undecided(f"{path} decides in pytest_ignore_collect", folder, found)

    def _ends_early(self, path: str, env: Env) -> bool:
        """Does a conftest skip itself here, as ``pytest.importorskip("torch")`` at its top does without torch? One that is loaded at the start fails instead."""
        reader = self._conftest(self.repo.root / path)
        return reader is not None and reader.end(env) == DEAD

    def _undecided(self, why: str, folder: str, found: Collection) -> None:
        """A conftest chooses among the files below it in a way that only the running program knows: none of them is judged."""
        found.unread.append(f"{why}, so the test files in {folder or 'the root folder'} are not judged")


def _joined(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def _is_collected(path: str, wanted: _Patterns, doctests: bool) -> bool:
    return wanted.match(path) or (doctests and path.rpartition("/")[2] not in ("setup.py", "__main__.py"))


def _is_under(path: str, folder: str) -> bool:
    """*path* is *folder* or lies below it; "" is the root of the repository."""
    return not folder or path == folder or path.startswith(folder + "/")


def _is_above(path: str, folder: str) -> bool:
    return path != folder and _is_under(folder, path)


def _existing(cwd: Path, name: str) -> list[Path]:
    """The files and folders that a word names, a file name pattern included."""
    path = Path(os.path.normpath(cwd / name))
    if path.exists():
        return [path]
    return sorted(cwd.glob(name)) if re.search(r"[*?\[]", name) and not Path(name).is_absolute() else []
