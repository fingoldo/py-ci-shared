"""``[tool.py_ci_shared]``: the per-repo table that enables gates and gives them their arguments.

Shape::

    [tool.py_ci_shared]
    enable = ["naive_utcnow", "identity_comparisons"]   # gates run with their defaults (plus path injection)
    budget = "warn"                                      # "warn" (default), "fail" or "off"
    skip = "ok"                                          # "ok" (default) or "fail": a gate that skips (nothing to judge) fails the run
    resource_leak_guard = true                           # also load the py_ci_shared.resource_leak_guard pytest plugin
    stub_signature_guard = true                          # also load the py_ci_shared.stub_signature_guard pytest plugin
    secret_safe_test_output = true                       # also load py_ci_shared.secret_safe_test_output (redacted reports)
    offline_suite_without_credentials = true             # also load py_ci_shared.offline_suite_without_credentials

    [tool.py_ci_shared.gates.function_length]            # a table enables the gate and holds its kwargs
    files = ["src/**/*.py"]
    root = "."
    baseline_path = "tests/baselines/function_length.json"

    [tool.py_ci_shared.gates.rounds_format]              # a second run of one module under another name
    module = "audit_round_format"
    entry = "assert_rounds_countable"
    audits_dir = "audits/implemented/2026-09-24"

Reserved keys in a gate table (not passed to the gate): ``module``, ``entry``, ``budget_s``, ``enabled``.
Every other key is a keyword argument. Paths are relative to the repo root (see :func:`resolve_kwargs`).
"""

from __future__ import annotations
from .paths import display_root

import difflib
import glob as _glob
import inspect
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .corpus import refuse_unlistable
from .errors import ConfigError
from .source import resolve_cached

__all__ = [
    "BUDGET_MODES",
    "ConfigError",
    "GateRun",
    "RepoConfig",
    "find_repo_root",
    "load_config",
    "resolve_kwargs",
]

BUDGET_MODES = ("warn", "fail", "off")
SKIP_MODES = ("ok", "fail")
RESERVED_KEYS = frozenset({"module", "entry", "budget_s", "enabled"})
#: Boolean keys of the table that load the opt-in pytest plugin of the same name (``py_ci_shared.<key>``).
#: The keys of ``[tool.py_ci_shared]`` itself. `secret_shapes` is the data table of the tracked_secret_shapes gate (name = regex), read by that gate.
TABLE_KEYS = ("enable", "budget", "skip", "gates", "secret_shapes")
PLUGIN_KEYS = ("resource_leak_guard", "stub_signature_guard", "secret_safe_test_output", "offline_suite_without_credentials")

# Keyword names whose value is one path, and those whose value is a list of paths (globs expanded), for a parameter whose annotation says neither path nor text.
_PATH_KEYS = frozenset({"root", "repo", "repo_root", "path", "tracker", "verifier", "package_root", "readme_path", "manifest_path"})
_PATH_SUFFIXES = ("_dir", "_path", "_root")
_PATH_LIST_KEYS = frozenset({"files", "md_files", "roots", "scan_roots", "package_roots", "test_files", "paths", "audit_files", "test_paths", "catalogues"})
# Parameters the runner fills with the repo root when the table leaves them out.
_ROOT_PARAMS = ("repo_root", "root", "repo", "project_root")


@dataclass(frozen=True)
class GateRun:
    """One enabled gate: which module and entry function to call, with which keyword arguments."""

    name: str
    module: str
    entry: Optional[str]
    kwargs: dict[str, Any] = field(default_factory=dict)
    budget_s: Optional[float] = None


@dataclass(frozen=True)
class RepoConfig:
    """The parsed ``[tool.py_ci_shared]`` table of one repo."""

    repo_root: Path
    gates: tuple[GateRun, ...]
    budget: str = "warn"
    skip: str = "ok"
    resource_leak_guard: bool = False
    stub_signature_guard: bool = False
    secret_safe_test_output: bool = False
    offline_suite_without_credentials: bool = False

    def gate(self, name: str) -> GateRun:
        """The enabled gate *name*; ``naive-utcnow`` finds ``naive_utcnow``, as ``tool`` and the plugin's refresh do."""
        wanted = _canonical(name)
        for run in self.gates:
            if _canonical(run.name) == wanted:
                return run
        from .. import registry

        enabled_names = [run.name for run in self.gates]
        enabled = ", ".join(enabled_names) or "none"
        # 49-T10: say how to enable a real gate, and suggest the near-miss name of a typo.
        try:
            spec = registry.by_name(wanted)
        except KeyError:
            gates = [spec.name for spec in registry.GATES if spec.kind == "gate"]
            close = difflib.get_close_matches(wanted, [_canonical(n) for n in enabled_names], n=1) or difflib.get_close_matches(wanted, gates, n=1)
            hint = f' Did you mean "{close[0]}"?' if close else ""
            raise ConfigError(f"no gate is called {name!r}; `py-ci-shared list` shows every registered one (enabled: {enabled}).{hint}") from None
        if spec.kind != "gate":
            # A registered command-line tool or library (bandit_warn, pytest_run): enabling it cannot help.
            what = "a command-line tool" if spec.kind == "cli" else f"a {spec.kind} module"
            use = f"run it as `py-ci-shared tool {wanted}`" if spec.kind == "cli" else "import it from your own tests"
            raise ConfigError(f"{name!r} is {what}, not a gate: {use}; it cannot be listed in enable = [...].")
        hint = f'Add "{wanted}" to enable = [...] under [tool.py_ci_shared] to run it.'
        raise ConfigError(f"gate {name!r} is not enabled in [tool.py_ci_shared] of pyproject.toml (enabled: {enabled}). {hint}")


def _canonical(name: str) -> str:
    return name.replace("-", "_")


def _shown(pyproject: Path) -> str:
    """``<folder>/pyproject.toml`` for a message: the folder's name, not the machine's absolute path to it."""
    return f"{display_root(pyproject.parent)}/{pyproject.name}"


def find_repo_root(start: Optional[Path] = None) -> Path:
    """The nearest directory at or above *start* (default: cwd) holding a ``pyproject.toml``."""
    here = (start or Path.cwd()).resolve()
    for candidate in (here, *here.parents):
        if (candidate / "pyproject.toml").is_file():
            return candidate
    raise ConfigError(f"no pyproject.toml at or above {display_root(here)}")


def _bool_key(pyproject: Path, table: dict[str, Any], key: str) -> bool:
    value = table.get(key, False)
    if not isinstance(value, bool):
        raise ConfigError(f"{_shown(pyproject)}: [tool.py_ci_shared] {key} = {value!r}; expected true or false")
    return value


def load_config(repo_root: Path) -> Optional[RepoConfig]:
    """The repo's ``[tool.py_ci_shared]`` table, or None when the repo has none (the plugin then stays silent)."""
    from .._toml_compat import tomllib

    pyproject = Path(repo_root) / "pyproject.toml"
    if not pyproject.is_file():
        return None
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{_shown(pyproject)}: not valid TOML: {exc}") from exc
    table = data.get("tool", {}).get("py_ci_shared")
    if table is None:
        return None
    if not isinstance(table, dict):
        raise ConfigError(f"{_shown(pyproject)}: [tool.py_ci_shared] must be a table")
    budget = table.get("budget", "warn")
    if budget not in BUDGET_MODES:
        raise ConfigError(f"{_shown(pyproject)}: [tool.py_ci_shared] budget = {budget!r}; expected one of {BUDGET_MODES}")
    skip = table.get("skip", "ok")
    if skip not in SKIP_MODES:
        raise ConfigError(f"{_shown(pyproject)}: [tool.py_ci_shared] skip = {skip!r}; expected one of {SKIP_MODES}")
    valid = sorted({*TABLE_KEYS, *PLUGIN_KEYS})
    unknown = set(table) - set(valid)
    if unknown:
        raise ConfigError(
            f"{_shown(pyproject)}: unknown key(s) in [tool.py_ci_shared]: {sorted(unknown)}; valid keys: {', '.join(valid)}. "
            'Enable a gate with `enable = ["name"]`, or give it settings in a [tool.py_ci_shared.gates.<name>] table'
        )
    plugins = {key: _bool_key(pyproject, table, key) for key in PLUGIN_KEYS}
    runs = _gate_runs(pyproject, table)
    return RepoConfig(repo_root=Path(repo_root), gates=tuple(runs), budget=budget, skip=skip, **plugins)


def _enable_list(pyproject: Path, table: dict[str, Any]) -> list[str]:
    names = table.get("enable", [])
    # A string is iterable: enable = "naive_utcnow" used to enable the gates 'n', 'a', 'i', ... (audit 2026-10-03 K-7).
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        raise ConfigError(f"{_shown(pyproject)}: [tool.py_ci_shared] enable = {names!r}; expected a list of gate names")
    return names


def _section_value(pyproject: Path, name: str, section: dict[str, Any], key: str) -> Optional[str]:
    value = section.get(key)
    if value is not None and not (isinstance(value, str) and value):
        raise ConfigError(f"{_shown(pyproject)}: [tool.py_ci_shared.gates.{name}] {key} = {value!r}; expected a non-empty string")
    return value


def _budget_s(pyproject: Path, name: str, section: dict[str, Any]) -> Optional[float]:
    value = section.get("budget_s")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ConfigError(f"{_shown(pyproject)}: [tool.py_ci_shared.gates.{name}] budget_s = {value!r}; expected a positive number of seconds")
    return float(value)


def _gate_runs(pyproject: Path, table: dict[str, Any]) -> list[GateRun]:
    """The ``enable`` list, then one run per ``[tool.py_ci_shared.gates.<name>]`` table not set ``enabled = false``.

    Two runs may not share a name, dashes and underscores counted alike (one would shadow the other in ``run``)."""
    runs: list[GateRun] = []
    seen: dict[str, str] = {}

    def add(run: GateRun, where: str) -> None:
        other = seen.get(_canonical(run.name))
        if other is not None:
            hint = "a [tool.py_ci_shared.gates.<name>] table already enables its gate, so remove the name from `enable`"
            keep = hint if "`enable`" in (other, where) else "keep one"
            raise ConfigError(f"{_shown(pyproject)}: gate {run.name!r} is enabled twice: both {other} and {where}; {keep}")
        seen[_canonical(run.name)] = where
        runs.append(run)

    for name in _enable_list(pyproject, table):
        add(GateRun(name=name, module=name, entry=None), "`enable`")
    gates = table.get("gates", {})
    if not isinstance(gates, dict):
        raise ConfigError(f"{_shown(pyproject)}: [tool.py_ci_shared.gates] must be a table")
    for name, section in gates.items():
        if not isinstance(section, dict):
            raise ConfigError(f"{_shown(pyproject)}: [tool.py_ci_shared.gates.{name}] must be a table")
        enabled = section.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError(f"{_shown(pyproject)}: [tool.py_ci_shared.gates.{name}] enabled = {enabled!r}; expected true or false")
        if not enabled:
            continue
        module = _section_value(pyproject, name, section, "module")
        run = GateRun(
            name=name,
            module=module or name,
            entry=_section_value(pyproject, name, section, "entry"),
            kwargs={k: v for k, v in section.items() if k not in RESERVED_KEYS},
            budget_s=_budget_s(pyproject, name, section),
        )
        add(run, f"[tool.py_ci_shared.gates.{name}]")
    return runs


def _is_path_key(key: str) -> bool:
    return key in _PATH_KEYS or key.endswith(_PATH_SUFFIXES)


def _annotation(param: Optional[inspect.Parameter]) -> str:
    if param is None or param.annotation is inspect.Parameter.empty:
        return ""
    ann = param.annotation
    return ann if isinstance(ann, str) else repr(ann)


_COLLECTION_WORDS = ("Iterable", "Sequence", "list", "List", "tuple", "Tuple", "set", "Set", "Collection")


def _outside_collections(ann: str) -> str:
    """*ann* with every ``Iterable[...]``/``list[...]``/... subscript cut out, brackets matched."""
    out, i = [], 0
    while i < len(ann):
        word = next((w for w in _COLLECTION_WORDS if ann.startswith(w + "[", i) and (i == 0 or not (ann[i - 1].isalnum() or ann[i - 1] == "_"))), None)
        if word is None:
            out.append(ann[i])
            i += 1
            continue
        depth, j = 0, i + len(word)
        while j < len(ann):
            depth += {"[": 1, "]": -1}.get(ann[j], 0)
            j += 1
            if depth == 0:
                break
        i = j
    return "".join(out)


#: An annotation that takes text. Without ``Path`` beside it the gate does something else with the text than open it: it hands a pathspec to git, compares it
#: with the start of a name, or joins it to the root itself and shows it as it was written.
_TEXT = re.compile(r"\bstr\b")


def _wants_paths(key: str, param: Optional[inspect.Parameter]) -> tuple[bool, bool]:
    """``(one path, list of paths)`` for *key*: from the parameter's annotation when that names ``Path`` or ``str``, else from its name.

    Both are true for ``Union[str, Path, Iterable[...]]``: one path or many, so a plain string stays one path (a
    directory the gate enumerates) and only a glob or a list becomes a list."""
    ann = _annotation(param)
    if "Path" in ann:
        many = any(word in ann for word in _COLLECTION_WORDS)
        return ((not many) or "Path" in _outside_collections(ann), many)
    if _TEXT.search(ann):
        return (False, False)
    return (_is_path_key(key), key in _PATH_LIST_KEYS)


#: An annotation that takes a set and nothing else. ``Sequence[str] | frozenset[str]`` and ``Collection[str]`` take a list as it is.
_ONLY_A_SET = re.compile(r"(?:(?:typing\.)?Optional\[)?(?:\w+\.)*(?P<kind>frozenset|FrozenSet|AbstractSet|set|Set)(?:\[.*\])?\]?(?:\|None)?")


def _as_a_set(values: list[Any], param: Optional[inspect.Parameter]) -> Optional["set[Any] | frozenset[Any]"]:
    """*values* as the set that *param* takes, or ``None`` when it takes something else. TOML has lists only, and ``names - ["a"]`` is a TypeError."""
    written = _annotation(param).strip("\"'").replace("<class '", "").replace("'>", "").replace(" ", "")
    match = _ONLY_A_SET.fullmatch(written)
    if match is None:
        return None
    members = (tuple(v) if isinstance(v, list) else v for v in values)
    return set(members) if match["kind"] in ("set", "Set") else frozenset(members)


def _expand(repo_root: Path, item: str) -> list[Path]:
    if any(ch in item for ch in "*?["):
        # The ROOT is escaped: a checkout under "proj[1]" read "[1]" as a character class and every glob matched
        # nothing (audit 2026-10-03 K-3). A glob that matches nothing is a config error, never an empty corpus.
        if "**" in item:
            _listable(repo_root, item)  # glob passes over a folder that it cannot list, and the files in it go unjudged
        pattern = _glob.escape(str(repo_root)) + "/" + item
        found = sorted(Path(p) for p in _glob.glob(pattern, recursive=True) if "__pycache__" not in Path(p).parts)
        if not found:
            raise ConfigError(f"{item!r} matches no file under {display_root(repo_root)}; fix the glob or remove it")
        resolved_root = repo_root.resolve()
        return [_inside_root(resolved_root, path, item) for path in found]
    return [_inside_root(repo_root.resolve(), repo_root / item, item)]


def _listable(repo_root: Path, item: str) -> None:
    """Raise ``CorpusError`` for a folder below the fixed start of the glob *item* that cannot be listed."""
    start = repo_root
    for part in Path(item).parts:
        if any(ch in part for ch in "*?["):
            break
        start = start / part
    for _, folders, _ in os.walk(start, onerror=refuse_unlistable(repo_root)):  # walk-ok: dot folders, .claude among them, are pruned below
        folders[:] = [name for name in folders if not name.startswith(".") and name != "__pycache__"]


def _inside_root(resolved_root: Path, path: Path, item: str) -> Path:
    """*path* when it resolves under *resolved_root* (the repository root already resolved); a ConfigError otherwise.

    An absolute item replaces the root in ``repo_root / item`` and ``..`` climbs out of it, so a config entry such as ``/etc`` or
    ``../../other/**/*.py`` would make a gate read files outside the checkout: a silent, machine-dependent input.
    """
    try:
        resolve_cached(path).relative_to(resolved_root)  # remembered per process: every glob match is resolved once, not once per config load
    except ValueError as exc:
        raise ConfigError(f"{item!r} resolves outside the repository root {display_root(resolved_root)}; a corpus entry must stay inside it") from exc
    return path


def resolve_kwargs(func: Callable[..., Any], kwargs: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    """Turn TOML values into the call's arguments.

    A parameter annotated with ``Path`` gets paths: a string becomes ``repo_root / value``, a list becomes paths with
    globs expanded (``**`` recursive). One annotated with ``str`` alone gets the text as it stands in the table, whatever it is called.
    Without an annotation the key's name decides: ``root``, ``repo_root``,
    ``*_dir``, ``*_path``, ``*_root`` ... take one path, ``files``, ``roots``, ``md_files`` ... a list. A parameter
    named ``repo_root``/``root``/``repo``/``project_root`` that the table leaves out is set to the repo root.
    A list for a parameter that takes a set becomes one. Unknown keys raise :class:`ConfigError` naming the signature.
    """
    params = inspect.signature(func).parameters
    accepts_any = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    unknown = [k for k in kwargs if k not in params and not accepts_any]
    if unknown:
        raise ConfigError(f"{func.__module__}.{func.__name__} takes no argument(s) {unknown}; it takes {list(params)}")
    out: dict[str, Any] = {}
    for key, value in kwargs.items():
        one, many = _wants_paths(key, params.get(key))
        if isinstance(value, str) and (one or many):
            out[key] = repo_root / value if one and not (many and any(ch in value for ch in "*?[")) else _expand(repo_root, value)
        elif isinstance(value, list) and (one or many) and all(isinstance(v, str) for v in value):
            out[key] = [p for v in value for p in _expand(repo_root, v)]
        else:
            as_a_set = _as_a_set(value, params.get(key)) if isinstance(value, list) else None
            out[key] = value if as_a_set is None else as_a_set
    for name in _ROOT_PARAMS:
        if name in params and name not in out and params[name].kind != inspect.Parameter.VAR_KEYWORD:
            out[name] = repo_root
    return out
