"""Scanner tests for registry_invariants, split verbatim out of the former tests/test_code_audit.py."""

from __future__ import annotations

from pathlib import Path
import pytest

from py_ci_shared.code_audit import (
    Finding,
    run_all,
    scan_mutable_defaults,
)

from ._helpers import _scanner_function, _write


def test_registry_and_facade_are_in_bijection():
    """F10/F207 regression: registered scanners and the package's public ``scan_*`` surface must be
    the SAME set. Before the fix two scanners were exported but unregistered (so run_all/--check
    could never reach them) and 21 were registered but not importable from the package."""
    import py_ci_shared.code_audit as facade

    registered = {_scanner_function(fn).__name__ for fn in facade.get_scanners().values()}
    exported = {name for name in facade.__all__ if name.startswith("scan_")}
    assert registered - exported == set(), "registered but not exported"
    assert exported - registered == set(), "exported but not registered"
    for name in exported:
        assert callable(getattr(facade, name, None)), name


def test_every_emitted_check_id_is_selectable():
    """F199 regression: an id printed in ``Finding.check`` must be runnable via ``--check``/``checks=``.
    Nine emitted ids (e.g. ``unbounded_retry_loop``) resolved to nothing, so a reader handed one
    could not re-run it and a baseline keyed on it could not be mapped back to a scanner."""
    import ast

    from py_ci_shared.code_audit import registry as _registry

    pkg = Path(_registry.__file__).parent
    emitted = set()
    for module in sorted(pkg.glob("*.py")):
        tree = ast.parse(module.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Finding"):
                continue
            for kw in node.keywords:
                if kw.arg == "check" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    emitted.add(kw.value.value)
    assert emitted, "no literal Finding(check=...) ids found - the harvest broke, not the invariant"
    unresolvable = sorted(cid for cid in emitted if _registry.resolve_check(cid) is None)
    assert unresolvable == []


def test_finding_rejects_a_severity_outside_the_vocabulary():
    """F210 regression: the P0/P1/P2/Low contract was documented in a docstring and enforced nowhere,
    which is how a ``severity="Medium"`` made one scanner's entire output invisible (F09)."""
    from py_ci_shared.code_audit._base import SEVERITIES

    assert SEVERITIES, "the severity vocabulary is empty"
    for severity in SEVERITIES:
        assert Finding(check="c", severity=severity, file="f.py", line=1, snippet="", detail="d").severity == severity
    with pytest.raises(ValueError, match="severity must be one of"):
        Finding(check="c", severity="Medium", file="f.py", line=1, snippet="", detail="d")


def test_no_scanner_emits_a_severity_outside_the_vocabulary(tmp_path: Path):
    """F09 regression: running the whole registry over a corpus that trips many rules must not
    produce a severity the CLI's filter cannot see."""
    from py_ci_shared.code_audit._base import SEVERITIES

    _write(
        tmp_path,
        "bad.py",
        """
class NeverRaisedError(Exception):
    pass

def g(items=[]):
    items.append(1)
    try:
        pass
    except:
        pass
""",
    )
    findings = run_all(tmp_path, parallel=False)
    assert findings
    assert {f.severity for f in findings} <= set(SEVERITIES)


def test_run_all_parallel_runs_a_runtime_registered_scanner(tmp_path: Path):
    """F04 regression: the parallel path (the default) looked every scanner up by name in the
    WORKER's registry, which holds only the built-ins, so any scanner added through the public
    register_scanner() died with KeyError and took the whole run's output with it."""
    import functools

    from py_ci_shared.code_audit import register_scanner
    from py_ci_shared.code_audit.registry import _SCANNERS

    _write(tmp_path, "bad.py", "def f(items=[]):\n    items.append(1)\n")
    name = "runtime_registered_probe"
    register_scanner(name, functools.partial(scan_mutable_defaults), allow_override=True)
    try:
        checks = [name, "mutable_default", "bare_except", "nan_equality", "console_unicode"]
        findings = run_all(tmp_path, checks=checks, parallel=True)
    finally:
        _SCANNERS.pop(name, None)
    assert any(f.check == "mutable_default" for f in findings)


def test_run_all_parallel_keeps_an_unpicklable_runtime_scanner(tmp_path: Path):
    """A locally-defined scanner cannot cross a process boundary at all; it must still run, in-process."""
    from py_ci_shared.code_audit import register_scanner
    from py_ci_shared.code_audit.registry import _SCANNERS

    _write(tmp_path, "ok.py", "x = 1\n")
    name = "unpicklable_probe"
    marker = Finding(check="unpicklable_probe", severity="Low", file="ok.py", line=1, snippet="x = 1", detail="d")
    register_scanner(name, lambda root, exclude_dirs=None: [marker], allow_override=True)
    try:
        checks = [name, "mutable_default", "bare_except", "nan_equality", "console_unicode"]
        findings = run_all(tmp_path, checks=checks, parallel=True)
    finally:
        _SCANNERS.pop(name, None)
    assert marker in findings


def _oom_outside_parent(root, exclude_dirs=None, *, parent_pid: int):
    """Runs out of memory in any process but ``parent_pid`` -- a scanner that fits alone but not beside its pool siblings."""
    import os

    if os.getpid() != parent_pid:
        raise MemoryError
    return [Finding(check="oom_probe", severity="Low", file="ok.py", line=1, snippet="x = 1", detail="ran in the parent")]


def test_run_all_reruns_in_process_a_scanner_that_ran_out_of_memory_in_a_worker(tmp_path: Path):
    """Every pool worker parses the corpus on its own, so a heavy scanner could hit MemoryError there, be logged as failed and
    return nothing, which a baseline gate then read as "every finding of this check was fixed". It must be re-run in-process."""
    import functools
    import os

    from py_ci_shared.code_audit import register_scanner
    from py_ci_shared.code_audit.registry import _SCANNERS

    _write(tmp_path, "ok.py", "x = 1\n")
    name = "oom_probe"
    register_scanner(name, functools.partial(_oom_outside_parent, parent_pid=os.getpid()), allow_override=True)
    try:
        checks = [name, "mutable_default", "bare_except", "nan_equality", "console_unicode"]
        findings = run_all(tmp_path, checks=checks, parallel=True)
    finally:
        _SCANNERS.pop(name, None)
    assert [f.detail for f in findings if f.check == name] == ["ran in the parent"]


def test_run_all_survives_one_failing_scanner(tmp_path: Path):
    """F216 regression: an exception in one scanner aborted pool.map (and the sequential loop),
    discarding every other scanner's findings."""
    from py_ci_shared.code_audit import register_scanner
    from py_ci_shared.code_audit.registry import _SCANNERS

    _write(tmp_path, "bad.py", "def f(items=[]):\n    items.append(1)\n")

    def _boom(root, exclude_dirs=None):
        raise RuntimeError("pathological file")

    register_scanner("boom_probe", _boom, allow_override=True)
    try:
        findings = run_all(tmp_path, checks=["boom_probe", "mutable_default"], parallel=False)
    finally:
        _SCANNERS.pop("boom_probe", None)
    assert [f.check for f in findings] == ["mutable_default"]


def test_snippet_is_correct_after_a_form_feed(tmp_path: Path):
    """F61 regression: str.splitlines() also breaks on the form feed a Python file may use as a
    section separator, which the tokenizer does not count -- every snippet after one was the
    following line's text while Finding.line stayed right."""
    _write(tmp_path, "ff.py", "x = 1\n\x0c\ndef f():\n    try:\n        pass\n    except:\n        pass\n")
    findings = [f for f in run_all(tmp_path, checks=["bare_except"], parallel=False)]
    assert findings
    assert findings[0].line == 6
    assert findings[0].snippet == "except:"


def test_parse_cache_is_shared_with_core_and_clearable(tmp_path: Path):
    """F208 regression + 35-F2: the scanners' tree cache is ``_core.source``'s (one parse per file per run, one verdict on whether a file parses), and clearing it releases the trees."""
    from py_ci_shared._core import source
    from py_ci_shared.code_audit import _base

    _base.clear_parse_cache()
    assert source.parse_cache_size() == 0
    f = tmp_path / "m.py"
    f.write_text("x = 1\n", encoding="utf-8")
    tree = _base._safe_parse(f)
    assert tree is source.parse_file(f), "two caches would hand out two different trees"
    assert source.parse_cache_size() == 1
    _base.clear_parse_cache()
    assert source.parse_cache_size() == 0


def test_safe_parse_reads_a_bom_file_like_core(tmp_path: Path):
    """35-F2: the plain-UTF-8 reader kept U+FEFF and skipped the file; both layers now decode as the interpreter does."""
    from py_ci_shared.code_audit import _base

    f = tmp_path / "bom.py"
    f.write_bytes(b"\xef\xbb\xbfx = 1\n")
    assert _base._safe_parse(f) is not None


def test_iter_py_files_never_resolves_a_path(tmp_path: Path, monkeypatch):
    """F209 regression: Path.resolve() ran on the CONSTANT root once per candidate file, a
    syscall-bound call repeated ~111k times on a 1500-file tree with 74 scanners.

    The walk is now a pruned ``os.walk``, so it needs no resolve() for a file: every path it yields is
    below ``root`` by construction, which is the whole reason the resolve() was there. The root itself
    is resolved once per process, to find out which repository it lies in; every later scan needs none."""
    from py_ci_shared.code_audit import _base

    for i in range(8):
        (tmp_path / f"m{i}.py").write_text("x = 1\n", encoding="utf-8")

    resolved: "list[Path]" = []
    real = Path.resolve

    def recording(self, *a, **kw):
        resolved.append(self)
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "resolve", recording)
    assert len(list(_base._iter_py_files(tmp_path, _base._DEFAULT_EXCLUDE_DIRS))) == 8
    assert set(resolved) <= {tmp_path}
    resolved.clear()
    assert len(list(_base._iter_py_files(tmp_path, _base._DEFAULT_EXCLUDE_DIRS))) == 8
    assert resolved == []


def test_iter_py_files_does_not_open_the_hypothesis_cache(tmp_path: Path, monkeypatch):
    """``.hypothesis`` is a local cache of extensionless constants files (3,277 of autopsia's 3,356 extensionless files): each was opened for a shebang by every one of ~74 scanners."""
    from py_ci_shared.code_audit import _base

    (tmp_path / "m.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "deploy").write_text("#!/usr/bin/env python3\nx = 1\n", encoding="utf-8")
    (tmp_path / ".hypothesis" / "constants").mkdir(parents=True)
    for i in range(5):
        (tmp_path / ".hypothesis" / "constants" / f"{i:04x}").write_text("#!/usr/bin/env python\n", encoding="utf-8")
    opened: list[str] = []
    real = Path.open

    def recording(self, *a, **kw):
        opened.append(self.as_posix())
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "open", recording)
    files = [p.relative_to(tmp_path).as_posix() for p in _base._iter_py_files(tmp_path, _base._DEFAULT_EXCLUDE_DIRS)]
    assert files == ["bin/deploy", "m.py"]
    assert not [o for o in opened if ".hypothesis" in o]


@pytest.mark.parametrize(
    ("argument", "expected"),
    [
        ("Queries.SELECT_ALL", "SELECT * FROM t"),  # F215: only tree.body was scanned, so a repository keeping its SQL in a class got no findings
        ("Queries.TWICE", "?"),
        ("Other.SELECT_ALL", "?"),
        ("text(Queries.SELECT_ALL + ' WHERE a = :a').bindparams(a=1)", "SELECT * FROM t WHERE a = :a"),
        ("sql.SQL('SELECT * FROM {}').format(table)", "SELECT * FROM {}"),
        ("'SELECT * FROM %s' % table", "SELECT * FROM %s"),
        ("f'SELECT * FROM {table} WHERE a = {LIMIT}'", "SELECT * FROM ? WHERE a = 5"),
        ("dedent(LONG).strip()", "\n    SELECT 1\n"),
        ("', '.join(columns)", "?"),
        ("LOOP", "?x"),
        ("build()", "?"),
    ],
)
def test_the_sql_of_an_expression(argument, expected):
    import ast

    from py_ci_shared._core.sql_text import executed_sql

    source = (
        "class Queries:\n    SELECT_ALL = 'SELECT * FROM t'\n    TWICE = 'a'\n    TWICE = 'b'\n\n\nLIMIT = 5\nLONG = \"\"\"\n    SELECT 1\n\"\"\"\n"
        "LOOP = (LOOP + 'x').strip()\n\n\ndef run(cur, table, columns):\n    cur.execute(ARGUMENT)\n    cur.execute(query=ARGUMENT)\n    cur.execute()\n"
    )
    tree = ast.parse(source.replace("ARGUMENT", argument))
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "execute"]
    assert [executed_sql(call, tree) for call in calls] == [expected, expected, "?"]


def test_every_shared_gate_counterpart_is_a_registered_scanner_whose_module_names_its_gate():
    """Each scanner with a py-ci-shared gate for the same class says so in its module docstring, and says it the same
    way the table does: a renamed gate, or a scanner dropped from the table, makes the two disagree here."""
    import sys

    from py_ci_shared.code_audit import get_scanners
    from py_ci_shared.code_audit.registry import SHARED_GATE_COUNTERPARTS

    scanners = get_scanners()
    assert len(SHARED_GATE_COUNTERPARTS) >= 18
    for name, gate in SHARED_GATE_COUNTERPARTS.items():
        assert name in scanners, f"{name} is in SHARED_GATE_COUNTERPARTS but is not a registered scanner"
        assert gate.startswith("py_ci_shared.") and gate.count(".") == 1, gate
        module = sys.modules[_scanner_function(scanners[name]).__module__]
        doc = module.__doc__ or ""
        assert (
            f"Shared-gate counterpart: {gate} " in doc or f"Shared-gate counterpart for {name}: {gate} " in doc
        ), f"{module.__name__}'s docstring does not name {gate} as the counterpart of {name}"


def test_every_module_that_names_a_shared_gate_is_in_the_table():
    """The reverse direction: a scanner module whose docstring names a gate must be listed, so the table is complete."""
    import re

    import py_ci_shared.code_audit as impl
    from py_ci_shared.code_audit.registry import SHARED_GATE_COUNTERPARTS

    gates = set(SHARED_GATE_COUNTERPARTS.values())
    named = set()
    for path in Path(impl.__file__).parent.glob("*.py"):
        named.update(re.findall(r"Shared-gate counterpart(?: for \w+)?: (py_ci_shared\.\w+)", path.read_text(encoding="utf-8")))
    assert named, "no scanner module names a shared gate; the docstring pattern changed"
    assert named - gates == set(), "a module names a gate the table does not list"


def test_duplicate_scanner_registration_error_names_allow_override():
    """The refusal tells the caller to pass allow_override=True; that flag must replace the scanner it names."""
    from py_ci_shared.code_audit import register_scanner
    from py_ci_shared.code_audit.registry import _SCANNERS

    name = "printed_advice_duplicate_probe"

    def first(root, exclude_dirs=None):
        return []

    def second(root, exclude_dirs=None):
        return []

    register_scanner(name, first)
    try:
        with pytest.raises(ValueError, match=r"pass allow_override=True"):
            register_scanner(name, second)
        register_scanner(name, second, allow_override=True)
        assert _SCANNERS[name] is second
    finally:
        _SCANNERS.pop(name, None)
