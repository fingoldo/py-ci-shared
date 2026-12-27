"""Importing a module has no side effects: no network, no environment writes, no forbidden files.

Two halves of one rule, which the consuming repos carried as separate copies.

THE PROBE. Importing a package must not open a socket, call ``urlopen``, write ``os.environ`` or open a database
file. A module that does so at import time blocks every ``import`` on the network, fails offline and in sandboxes,
and multiplies the side effect by every pytest-xdist worker that collects it. pyutilz, glossum and llm_bench each ran
a subprocess that patched those primitives and imported the package. They had drifted: pyutilz printed a violation a
module had swallowed and exited 0; its environment block had been written and then switched off; only glossum
failed on a swallowed violation. :func:`assert_imports_have_no_side_effects` runs the one probe, and any recorded
violation fails whether or not the module caught the exception.

THE SCAN. A TEST module that writes ``os.environ`` at import time leaks the write into every later test the same
xdist worker runs, and which tests those are changes with the distribution -- so it fails a different innocent file
each run (mlframe: a module-level ``os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")`` disabled the GPU for ~70
tests). The probe cannot see test modules, which pytest imports; :func:`assert_no_new_import_time_env_mutations`
reads them instead. Existing sites may sit in a baseline keyed by file and statement text, not line number, so a
comment added above one does not re-report it; a baseline entry nothing reproduces fails.
"""

from __future__ import annotations
from ._core.scan import unparsed_listing
from ._core.outcome import entries_word

import ast
from ._core.paths import display_root
from ._core.outcome import refresh_hint, refreshed_skip, unevaluated_skip
from ._core.unparse import unparse_stable
import json
import logging
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ._core import DEFAULT_EXCLUDE, BaselineGrowthError, ImportAliases, child_nodes, iter_files, load_json, refresh_requested, write_ratchet
from ._core.shared_helpers import assigned, is_main_guard
from ._core.source import spelled_out
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

logger = logging.getLogger(__name__)

__all__ = [
    "ENV_REFRESH_FLAG",
    "ProbeResult",
    "assert_imports_have_no_side_effects",
    "assert_no_new_import_time_env_mutations",
    "find_import_time_env_mutations",
    "import_time_env_mutations",
    "probe_import_side_effects",
]

ENV_REFRESH_FLAG = "--refresh-import-env-mutation-baseline"

_GLOBAL_STATE_WRITERS = frozenset({"setdefault", "update", "pop", "clear", "popitem"})
_ENV_WRITERS = frozenset({"os.putenv", "os.unsetenv"})
_ENV_WORDS = ("environ", "putenv", "unsetenv")


def _is_environ(node: ast.AST, aliases: Optional[ImportAliases] = None) -> bool:
    if isinstance(node, ast.Attribute) and node.attr == "environ":
        return True
    if isinstance(node, ast.Name) and node.id == "environ":
        return True
    return aliases is not None and aliases.qualified_name(node) == "os.environ"


def _import_time_nodes(tree: ast.Module):
    """Every node evaluated at import time: module-level ``if``/``try``/``with``/``for`` bodies, a class BODY (it runs
    when the class statement does), and a function's decorators and default values -- never a function's own body."""
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.extend(node.decorator_list)
            stack.extend(node.args.defaults)
            stack.extend(d for d in node.args.kw_defaults if d is not None)
            continue
        if isinstance(node, ast.If) and is_main_guard(node):
            stack.extend(node.orelse)  # no import runs the block itself
            continue
        if isinstance(node, ast.Lambda):
            stack.extend(node.args.defaults)
            stack.extend(d for d in node.args.kw_defaults if d is not None)
            continue
        if isinstance(node, ast.ClassDef):
            stack.extend(node.decorator_list)
            stack.extend(node.bases)
            stack.extend(kw.value for kw in node.keywords)
            stack.extend(node.body)
            continue
        yield node
        stack.extend(child_nodes(node))


def import_time_env_mutations(tree: ast.Module) -> list[tuple[int, str]]:
    """``[(line, statement text), ...]`` for each import-time ``os.environ`` write, ``del`` or ``putenv``/``unsetenv``,
    however ``environ`` was imported (``from os import environ as E``)."""
    aliases = ImportAliases.from_tree(tree)
    out: list[tuple[int, str]] = []
    for node in _import_time_nodes(tree):
        hit = False
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = [node.target] if isinstance(node, ast.AugAssign) else [target for target, _ in assigned(node)]
            hit = any(
                (isinstance(t, ast.Subscript) and _is_environ(t.value, aliases)) or (isinstance(node, ast.AugAssign) and _is_environ(t, aliases))
                for t in targets
            )
        elif isinstance(node, ast.Delete):
            hit = any(isinstance(t, ast.Subscript) and _is_environ(t.value, aliases) for t in node.targets)
        elif isinstance(node, ast.Call):
            f = node.func
            hit = (
                isinstance(f, ast.Attribute) and ((f.attr in _GLOBAL_STATE_WRITERS and _is_environ(f.value, aliases)) or f.attr in ("putenv", "unsetenv"))
            ) or (aliases.qualified_name(f) in _ENV_WRITERS)
        if hit:
            out.append((getattr(node, "lineno", 0), unparse_stable(node)[:160]))
    return sorted(out)


def _scan_env_check(root: Path, pattern: str) -> FileCheck:
    if not root.is_dir():
        logger.warning("%s is not a directory, nothing examined", root)
        return FileCheck([], lambda parsed: None, lambda scan: (0, [], []), min_files=0)
    files = iter_files(root, (pattern,), exclude=DEFAULT_EXCLUDE)  # a folder that cannot be listed raises: it must not read as clean
    keys: list[str] = []

    def visit(parsed: ParsedFile) -> None:
        spelled = spelled_out(parsed.source)
        if not any(word in spelled for word in _ENV_WORDS):
            return  # a write, del or putenv names `environ`, `putenv` or `unsetenv` (under any import alias): a file spelling none of them has none
        seen: Counter[str] = Counter()
        for _line, text in import_time_env_mutations(parsed.tree):
            base = f"{parsed.rel}::{text}"
            keys.append(base if seen[base] == 0 else f"{base}#{seen[base]}")
            seen[base] += 1

    def finish(scan: ScanResult) -> "tuple[int, list[str], list[str]]":
        return scan.parsed_count, keys, [u.render() for u in scan.unparsed]

    return FileCheck(files, visit, finish, rel_root=Path(root))


def _find_check(root: Path, *, pattern: str = "test_*.py") -> FileCheck:
    def verdict(result: Any) -> "tuple[int, list[str]]":
        parsed, keys, _unparsed = result
        return parsed, keys

    return _scan_env_check(root, pattern).then(verdict)


def find_import_time_env_mutations(root: Path, *, pattern: str = "test_*.py") -> tuple[int, list[str]]:
    """``(files parsed, ["<relpath>::<statement>", ...])`` under *root*; repeats in one file are numbered ``#1``, ``#2``.
    Files are decoded BOM-safe; a file that cannot be parsed is not counted (the assert reports it)."""
    return run_check(_find_check(root, pattern=pattern))


def _rewrite_baseline(baseline_path: Path, current: "set[str]", request: Any) -> None:
    import pytest

    previous = dict.fromkeys(load_json(baseline_path), 1) if baseline_path.is_file() else None
    try:
        write_ratchet(
            baseline_path,
            dict.fromkeys(current, 1),
            gate="import-side-effects",
            previous=previous,
            render=lambda kept: json.dumps(sorted(kept), indent=2) + "\n",
            request=request,
        )
    except BaselineGrowthError as exc:
        pytest.fail(str(exc), pytrace=False)
    refreshed_skip(f"{baseline_path.name} rewritten with {len(current)} {entries_word(len(current))}")


def _assert_check(
    root: Path,
    baseline_path: Path | None = None,
    *,
    pattern: str = "test_*.py",
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh_flag: str = ENV_REFRESH_FLAG,
    refresh: Optional[bool] = None,
    request: Any = None,
) -> FileCheck:
    import pytest

    def verdict(result: Any) -> "None":
        parsed, keys, unparsed = result
        if parsed == 0 and not unparsed and min_files > 0:
            unevaluated_skip(f"no file matching {pattern!r} under {display_root(root)}: no test module can write os.environ at import time")
        if parsed < min_files:
            pytest.fail(
                f"only {parsed} file(s) matching {pattern!r} parsed under {display_root(root)}; expected at least {min_files} -- Check root, the scan has lost its subject"
            )
        current = set(keys)
        do_refresh = refresh if refresh is not None else refresh_requested(refresh_flag, request)
        if baseline_path is not None and do_refresh:
            _rewrite_baseline(baseline_path, current, request)
        if baseline_path is not None and not baseline_path.is_file():
            pytest.fail(f"baseline {baseline_path} does not exist, so nothing is accepted; create it with {refresh_hint(refresh_flag, 'import_side_effects')}")
        known: set[str] = set(load_json(baseline_path)) if baseline_path is not None else set()
        new = sorted(current - known)
        stale = sorted(known - current)
        problems: list[str] = []
        if unparsed and not allow_unparsed:
            problems.append(unparsed_listing(unparsed, newline="\n  "))
        if new:
            problems.append(
                f"{len(new)} module(s) write os.environ at IMPORT time, which leaks into every later test the same xdist worker "
                "runs. Use monkeypatch.setenv in the test or a fixture; if a variable must be set before a module-scope import, "
                "set it in conftest.py or move the import into the test:\n  " + "\n  ".join(new)
            )
        if stale:
            problems.append(
                f"{len(stale)} baseline {entries_word(len(stale))} no longer reproduced -- Remove them, or refresh with {refresh_flag}:\n  "
                + "\n  ".join(stale)
            )
        if problems:
            pytest.fail("\n".join(problems))

    return _scan_env_check(root, pattern).then(verdict)


@checked_per_file(_assert_check)
def assert_no_new_import_time_env_mutations(
    root: Path,
    baseline_path: Path | None = None,
    *,
    pattern: str = "test_*.py",
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh_flag: str = ENV_REFRESH_FLAG,
    refresh: Optional[bool] = None,
    request: Any = None,
) -> None:
    """Fail on an import-time environment write not in the baseline, on a stale baseline entry, on a file that cannot be
    parsed, on an empty scan, and on a *baseline_path* that does not exist.

    Without *baseline_path* every site fails. With it, a refresh rewrites it: *refresh*, *refresh_flag* (pytest option via
    *request*, or argv), or ``PY_CI_SHARED_REFRESH`` -- the env var reaches xdist workers, whose argv never carries it.
    """
    run_check(
        _assert_check(
            root,
            baseline_path,
            pattern=pattern,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            refresh_flag=refresh_flag,
            refresh=refresh,
            request=request,
        )
    )


_RESULT_TAG = "IMPORT_SIDE_EFFECT_PROBE_RESULT:"

_PROBE = r"""
import builtins, json, os, socket, sys

cfg = json.loads(sys.argv[1])
violations = []
_PLUMBING = {"os", "_collections_abc", "socket", "urllib.request", "builtins", "io", "codecs", "__main__"}


def _chain():
    # The modules whose code is on the stack for this call, innermost first, outside this probe and the stdlib plumbing it
    # patches, up to the import that is running it: `requests.get()` called by a first-party module's top level is that
    # module's side effect, while a dependency's own top level (behind an importlib frame) is the dependency's.
    names = []
    frame = sys._getframe(3)
    while frame is not None:
        if frame.f_code.co_filename.startswith("<frozen importlib"):
            break
        name = frame.f_globals.get("__name__", "")
        if frame.f_code.co_filename != "<string>" and name not in _PLUMBING and name not in names:
            names.append(name)
        frame = frame.f_back
    return names


def _record(what):
    chain = _chain()
    violations.append([what, chain[0] if chain else "", chain])


if cfg["block_network"]:
    class _BlockedSocket(socket.socket):
        def __init__(self, *a, **kw):
            _record(f"socket.socket(*{a!r}, **{kw!r})")
            raise RuntimeError("IMPORT-SIDE-EFFECT: socket opened at import time")

    socket.socket = _BlockedSocket
    import urllib.request

    def _blocked_urlopen(*a, **kw):
        _record(f"urllib.request.urlopen({a[:1]!r})")
        raise RuntimeError("IMPORT-SIDE-EFFECT: urlopen called at import time")

    urllib.request.urlopen = _blocked_urlopen

if cfg["block_environ"]:
    allowed = set(cfg["allowed_env_keys"])
    environ_cls = type(os.environ)
    _set, _del = environ_cls.__setitem__, environ_cls.__delitem__

    def _logged_set(self, key, value):
        if key not in allowed:
            # The key, never the value: what a module puts in the environment at import is usually a credential, and this
            # report is printed in full by a failing gate.
            _record(f"os.environ[{key!r}] = <{len(str(value))} chars>")
        _set(self, key, value)

    def _logged_del(self, key):
        if key not in allowed:
            _record(f"del os.environ[{key!r}]")
        _del(self, key)

    environ_cls.__setitem__, environ_cls.__delitem__ = _logged_set, _logged_del

if cfg["forbid_open_tokens"]:
    _open = builtins.open

    def _guarded_open(file, *a, **kw):
        text = str(file)
        for token in cfg["forbid_open_tokens"]:
            if token in text:
                _record(f"open({text!r})")
                raise RuntimeError(f"IMPORT-SIDE-EFFECT: open() of {text!r} at import time")
        return _open(file, *a, **kw)

    builtins.open = _guarded_open

failed, unimportable = [], []
_reset = tuple(cfg.get("reset_prefixes", ()))
for target in cfg["targets"]:
    if _reset:
        # Batch mode: the next target starts as if in a fresh interpreter as far as the modules under test go.
        for _name in [m for m in sys.modules if any(m == p or m.startswith(p + ".") for p in _reset)]:
            del sys.modules[_name]
    try:
        __import__(target)
    except ImportError as e:
        unimportable.append(f"{target}: ImportError: {e}")
    except Exception as e:
        (failed if "IMPORT-SIDE-EFFECT" in str(e) else unimportable).append(f"{target}: {type(e).__name__}: {e}")

print("IMPORT_SIDE_EFFECT_PROBE_RESULT:" + json.dumps({"violations": violations, "failed": failed, "unimportable": unimportable}))
"""


@dataclass
class ProbeResult:
    """What one probe run recorded: violations (even ones a module swallowed), failed imports, unimportable targets.

    Each violation is ``(what happened, the module whose code did it)``.
    """

    violations: list[tuple[str, str]] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    unimportable: list[str] = field(default_factory=list)
    crashed: list[str] = field(default_factory=list)
    #: Per violation, every module in the call chain that made it (innermost first), within the import running it.
    chains: list[list[str]] = field(default_factory=list)

    def merge(self, other: ProbeResult) -> None:
        """Fold *other* into this result."""
        self.violations += other.violations
        self.failed += other.failed
        self.unimportable += other.unimportable
        self.crashed += other.crashed
        self.chains += other.chains


def _run_probe(targets: list[str], cfg: dict, timeout: float, python: str, cwd: Path | None, env: dict[str, str] | None) -> ProbeResult:
    payload = json.dumps({**cfg, "targets": targets})
    try:
        proc = subprocess.run(
            [python, "-c", _PROBE, payload], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=cwd, env=env
        )
    except subprocess.TimeoutExpired as exc:
        logger.debug("probe timed out, reported as crashed: %s", type(exc).__name__)
        return ProbeResult(crashed=[f"{targets}: no result within {timeout}s"])
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(_RESULT_TAG):
            data = json.loads(line[len(_RESULT_TAG) :])
            return ProbeResult(
                [(v[0], v[1]) for v in data["violations"]],
                data["failed"],
                data["unimportable"],
                chains=[list(v[2]) if len(v) > 2 else [v[1]] for v in data["violations"]],
            )
    return ProbeResult(crashed=[f"{targets}: exit {proc.returncode} with no result line; stderr tail: {proc.stderr[-800:]}"])


def probe_import_side_effects(
    targets: Iterable[str],
    *,
    block_network: bool = True,
    block_environ: bool = False,
    allowed_env_keys: Iterable[str] = (),
    forbid_open_tokens: Iterable[str] = (),
    isolate: bool = False,
    isolate_batch: int = 1,
    reset_prefixes: Iterable[str] = (),
    timeout: float = 600,
    python: str | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> ProbeResult:
    """Import *targets* in a fresh interpreter with the chosen primitives patched, and report what happened.

    ``isolate=True`` gives each target its own interpreter, so one module's imports cannot hide another's side
    effect behind a cached import; the processes run on a thread pool, since each one waits without the GIL.

    ``isolate_batch=N`` (N > 1, with ``isolate=True``) is the opt-in cheaper form: one interpreter probes N targets in turn, and
    before each target the modules named by *reset_prefixes* (default: the top-level package of every target in the batch) are
    dropped from ``sys.modules``, so the first-party code is imported afresh for each target while the interpreter start-up and
    the third-party imports (numpy, pandas: not safe to unload) are paid once per batch. A third-party module's own side
    effect is then seen on the first target that imports it only, which is why the default stays one interpreter per target.
    """
    names = list(targets)
    cfg = {
        "block_network": block_network,
        "block_environ": block_environ,
        "allowed_env_keys": sorted(allowed_env_keys),
        "forbid_open_tokens": list(forbid_open_tokens),
    }
    exe = python or sys.executable
    run_env = env if env is not None else dict(os.environ)
    result = ProbeResult()
    if not isolate:
        result.merge(_run_probe(names, cfg, timeout, exe, cwd, run_env))
        return result
    batch = max(1, int(isolate_batch))
    groups = [names[i : i + batch] for i in range(0, len(names), batch)]
    prefixes = list(reset_prefixes)

    def run(group: list[str]) -> ProbeResult:
        if batch == 1:
            return _run_probe(group, cfg, timeout, exe, cwd, run_env)
        reset = prefixes or sorted({t.split(".")[0] for t in group})
        return _run_probe(group, {**cfg, "reset_prefixes": reset}, timeout, exe, cwd, run_env)

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(groups)))) as pool:
        for part in pool.map(run, groups):
            result.merge(part)
    return result


def _owned(origin: str, first_party: tuple[str, ...]) -> bool:
    return any(origin == pkg or origin.startswith(pkg + ".") for pkg in first_party)


def _attributed(chain: list[str], origin: str, owners: Optional[tuple[str, ...]]) -> str:
    """The module to name for a violation: the innermost first-party one when *owners* is given, else the innermost."""
    if owners is not None:
        return next((name for name in chain if _owned(name, owners)), origin)
    return origin


def assert_imports_have_no_side_effects(
    targets: Iterable[str],
    *,
    first_party: Iterable[str] | None = None,
    tolerate_unimportable: bool = False,
    allow_unparsed: bool = False,
    min_targets: int = 1,
    **probe_kw: Any,
) -> None:
    """Fail on a recorded side effect, a crashed probe, or (unless tolerated) a target that could not be imported.

    *first_party* names the packages whose own code is judged. A violation made by a dependency's own import-time code
    -- urllib3 opening a socket to test for IPv6, numpy setting an OpenBLAS variable -- is not the importing package's
    to fix, so with *first_party* given only violations with a first-party module in their call chain count: a
    first-party top level calling ``requests.get()`` counts even though urllib3 opens the socket. ``None`` counts
    everything.
    An import that FAILED because of a block always counts: the target cannot be imported offline. Remaining keyword
    arguments go to :func:`probe_import_side_effects`.
    """
    import pytest

    names = list(targets)
    if not names and min_targets > 0:
        unevaluated_skip("no import targets given: no package to probe for import-time side effects")
    if len(names) < min_targets:
        pytest.fail(f"only {len(names)} import target(s) given; expected at least {min_targets} -- Add the package and the subpackages worth probing")
    result = probe_import_side_effects(names, **probe_kw)
    owners = tuple(first_party) if first_party is not None else None
    chains = result.chains if len(result.chains) == len(result.violations) else [[origin] for _what, origin in result.violations]
    counted = sorted(
        {
            f"{what}  (from {_attributed(chain, origin, owners) or '?'})"
            for (what, origin), chain in zip(result.violations, chains)
            if owners is None or any(_owned(name, owners) for name in chain)
        }
    )
    problems: list[str] = []
    if counted or result.failed:
        problems.append("side effects at import time (Move them behind an explicit call the caller makes):\n  " + "\n  ".join(counted + result.failed))
    if result.crashed:
        problems.append("the probe itself did not finish -- Check the interpreter and timeout:\n  " + "\n  ".join(result.crashed))
    tolerate = tolerate_unimportable or allow_unparsed
    if result.unimportable and not tolerate:
        problems.append(
            "targets that could not be imported, so were not probed -- Fix the import, drop the target, or pass tolerate_unimportable=True for "
            "optional dependencies:\n  " + "\n  ".join(result.unimportable)
        )
    if result.unimportable and tolerate and len(result.unimportable) == len(names):
        problems.append("every target was unimportable, so nothing was probed -- Check the environment:\n  " + "\n  ".join(result.unimportable))
    if problems:
        pytest.fail("\n".join(problems))
