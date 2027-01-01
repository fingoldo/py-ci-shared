"""Tests for py_ci_shared.stub_signature_parity: the parameter rule, the static scan, and its teeth."""

from __future__ import annotations

import ast
import json
import sys
import types
from pathlib import Path

import pytest

import py_ci_shared.stub_signature_parity as gate
from py_ci_shared._core import EmptyScanError, UnparsedFilesError, lockstep, scan_python, source
from py_ci_shared._core.outcome import collect_notes
from py_ci_shared.stub_signature_parity import (
    assert_stub_signature_parity,
    find_stub_signature_parity,
    missing_parameters,
    params_of_callable,
    params_of_node,
)

BOM = b"\xef\xbb\xbf"
CANARY = Path(__file__).resolve().parent / "canary" / "stub_signature_parity"


def _corpus(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())
    return tmp_path


def _canary(tmp_path: Path, case: str) -> Path:
    for p in (CANARY / case).rglob("*.canary"):
        dest = tmp_path / p.relative_to(CANARY / case).with_suffix("")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(p.read_bytes())
    return tmp_path


def _missing(real_src: str, stub_src: str) -> list[str]:
    real = ast.parse(real_src).body[0]
    stub = ast.parse(stub_src).body[0]
    stub_node = stub.value if isinstance(stub, ast.Expr) else stub
    assert isinstance(real, (ast.FunctionDef, ast.AsyncFunctionDef))
    assert isinstance(stub_node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
    return missing_parameters(params_of_node(real), params_of_node(stub_node))


# ---- the rule ------------------------------------------------------------------------------------------------------


def test_the_three_dashboard_stubs_each_miss_exactly_the_new_parameter():
    assert _missing(
        "async def submit_approved(conn, submission_id, request, *, provider=None, expected_dry_run=None): ...",
        "async def _submit(conn, submission_id, request, provider=None): ...",
    ) == ["expected_dry_run"]
    # `*_a` takes positions, not the `limit=` the caller passes by keyword
    assert _missing("def missing_detail_transaction_ids(conn, ace_id, *, limit=200): ...", 'lambda *_a: ["t1"]') == ["limit"]
    assert _missing("def _questions_line(job_uid, fl_cid, saved_answers=None): ...", 'lambda job_uid, fl_cid: "q"') == ["saved_answers"]


def test_the_fixed_stubs_accept_everything():
    assert _missing("def f(conn, sid, *, provider=None, expected_dry_run=None): ...", "def s(conn, sid, provider=None, expected_dry_run=None): ...") == []
    assert _missing("def f(conn, ace_id, *, limit=200): ...", "lambda *_a, **_k: 1") == []
    assert _missing("def f(a, b, c=None): ...", "lambda a, b, c=None: 1") == []


@pytest.mark.parametrize(
    ("real", "stub", "missing"),
    [
        ("def f(a, b): ...", "lambda _x, _y: 1", []),  # required positionals may be renamed
        ("def f(a, b): ...", "lambda _x: 1", ["b"]),
        ("def f(a, b): ...", "lambda *a: 1", []),
        ("def f(a, b): ...", "lambda *, a, b: 1", []),  # same names, keyword-only: callable by keyword
        ("def f(a, /, b): ...", "lambda **k: 1", ["a", "b"]),  # positional-only needs a slot; `b` needs a slot or its name
        ("def f(a, b=1): ...", "lambda a, c=1: 1", ["b"]),  # a defaulted parameter is passed by keyword
        ("def f(*, k): ...", "lambda **kw: 1", []),
        ("def f(*args): ...", "lambda: 1", []),  # variadics name no parameter
        ("def f(a, **kw): ...", "lambda *x: 1", []),
        ("def f(): ...", "lambda x=1: 1", []),
    ],
)
def test_the_parameter_rule(real, stub, missing):
    assert _missing(real, stub) == missing


def test_live_signatures_agree_with_the_ast_reading():
    def real(a, /, b, c=1, *args, d, e=2, **kw):
        return a

    node = ast.parse("def real(a, /, b, c=1, *args, d, e=2, **kw): ...").body[0]
    assert isinstance(node, ast.FunctionDef)
    assert params_of_callable(real) == params_of_node(node)
    assert params_of_callable(object()) is None


# ---- the static scan -----------------------------------------------------------------------------------------------


def test_reports_the_three_motivating_stubs_by_test_target_and_parameter(tmp_path):
    found = find_stub_signature_parity(_canary(tmp_path, "violation"), use_git=False)
    assert [(f.path, f.line, f.rule) for f in found] == [("seed.py", 8, gate.RULE), ("seed.py", 12, gate.RULE), ("seed.py", 16, gate.RULE)]
    m0, m1, m2 = (f.message for f in found)
    assert m0.startswith("test_submit_reports_the_outcome: stub _submit(") and "seedpkg.real.submit_approved(" in m0
    assert m0.endswith("cannot accept expected_dry_run")
    assert "seedpkg.real.missing_detail_transaction_ids" in m1 and m1.endswith("cannot accept limit")
    assert "seedpkg.real._questions_line" in m2 and m2.endswith("cannot accept saved_answers")
    with pytest.raises(AssertionError, match="3 stub-signature-parity finding"):
        assert_stub_signature_parity(tmp_path, use_git=False)


def test_negative_control_the_fixed_stubs_are_not_reported(tmp_path):
    assert find_stub_signature_parity(_canary(tmp_path, "clean"), use_git=False) == []
    assert_stub_signature_parity(tmp_path, use_git=False)


REAL = "def fetch(conn, *, limit=10):\n    return conn\n\n\nclass Store:\n    def load(self, key, *, fresh=False):\n        return key\n"


@pytest.mark.parametrize(
    ("test_src", "expected"),
    [
        ('import pkg.real\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr("pkg.real.fetch", lambda conn: 1)\n', ["limit"]),
        ("from pkg import real\nfrom unittest import mock\n\ndef test_a():\n    mock.patch.object(real, 'fetch', lambda c: 1)\n", ["limit"]),
        ("from unittest.mock import patch\n\ndef test_a():\n    patch('pkg.real.fetch', side_effect=lambda c: 1)\n", ["limit"]),
        ("from pkg.real import Store\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(Store, 'load', lambda self, key: 1)\n", ["fresh"]),
        # a re-export is followed to the def
        ("from pkg import facade\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(facade, 'fetch', lambda c: 1)\n", ["limit"]),
        # the attribute or the dotted path behind a name, and the arguments by keyword
        ("from pkg import real\n\nNAME = 'fetch'\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(real, NAME, lambda c: 1)\n", ["limit"]),
        ("from pkg import real\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(target=real, name='fetch', value=lambda c: 1)\n", ["limit"]),
        ("from unittest.mock import patch\n\nMOD = 'pkg.real'\n\ndef test_a():\n    patch(f'{MOD}.fetch', new=lambda c: 1)\n", ["limit"]),
        (
            "from pkg import real\nfrom unittest import mock\n\ndef test_a():\n    mock.patch.object(target=real, attribute='fetch', new=lambda c: 1)\n",
            ["limit"],
        ),
        # a stub bound by name at module level
        ("from pkg import real\n\n_stub = lambda c: 1\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(real, 'fetch', _stub)\n", ["limit"]),
    ],
)
def test_target_spellings_resolve(tmp_path, test_src, expected):
    root = _corpus(tmp_path, {"pkg/__init__.py": "", "pkg/real.py": REAL, "pkg/facade.py": "from pkg.real import fetch\n", "tests/test_x.py": test_src})
    found = find_stub_signature_parity(root, use_git=False)
    assert len(found) == 1 and found[0].message.endswith("cannot accept " + ", ".join(expected)), found


def test_unresolvable_targets_are_left_to_the_plugin(tmp_path):
    src = (
        "import os\nfrom pkg import real\n\n"
        "def test_a(monkeypatch):\n"
        "    store = object()\n"
        "    monkeypatch.setattr(store, 'fetch', lambda: 1)\n"  # a local object: not resolvable statically
        "    monkeypatch.setattr(os, 'getcwd', lambda x: 1)\n"  # not in the tree
        "    monkeypatch.setattr(real, 'fetch', make_stub())\n"  # a stub the scan cannot see
        "    monkeypatch.setattr(real, 'LIMIT', 5)\n"
    )
    root = _corpus(tmp_path, {"pkg/__init__.py": "", "pkg/real.py": REAL + "LIMIT = 1\n", "tests/test_x.py": src})
    assert find_stub_signature_parity(root, use_git=False) == []


def test_scanned_from_inside_the_package_the_target_still_resolves(tmp_path):
    src = "from dashboard import db\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(db, 'borrowed', lambda: 1)\n"
    root = _corpus(tmp_path, {"dashboard/db.py": "def borrowed(*, autocommit=False):\n    return 1\n", "dashboard/tests/test_x.py": src})
    found = find_stub_signature_parity(root / "dashboard", use_git=False)
    assert len(found) == 1 and found[0].message.endswith("cannot accept autocommit")


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    plain = find_stub_signature_parity(_canary(tmp_path / "plain", "violation"), use_git=False)
    bom = find_stub_signature_parity(_canary(tmp_path / "bom", "bom"), use_git=False)
    assert plain and [(f.path, f.line, f.message) for f in bom] == [(f.path, f.line, f.message) for f in plain]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _canary(tmp_path, "violation")
    (root / "broken.py").write_bytes(b"def broken(:\n")
    with pytest.raises(UnparsedFilesError, match=r"broken.py"):
        find_stub_signature_parity(root, use_git=False)
    assert len(find_stub_signature_parity(root, use_git=False, allow_unparsed=True)) == 3


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_stub_signature_parity(tmp_path, use_git=False)


def test_a_baseline_accepts_the_recorded_findings(tmp_path, monkeypatch):
    root = _canary(tmp_path / "c", "violation")
    baseline = tmp_path / "baseline.json"
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")
    with pytest.raises(pytest.skip.Exception, match="3 entr"):
        assert_stub_signature_parity(root, baseline_path=baseline, refresh=True, use_git=False)
    _justify_entries(
        baseline, "tests/test_stub_signature_parity.py::test_a_baseline_accepts_the_recorded_findings", "stub-signature parity ratchet on the canary violation"
    )
    assert_stub_signature_parity(root, baseline_path=baseline, use_git=False)


# ---- teeth ---------------------------------------------------------------------------------------------------------


def _mutant(old: str, new: str, monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    source = Path(gate.__file__).read_text(encoding="utf-8")
    assert source.count(old) == 1, f"the substitution {old!r} no longer matches the gate's source"
    module = types.ModuleType("py_ci_shared._stub_signature_parity_mutant")
    module.__package__ = "py_ci_shared"
    monkeypatch.setitem(sys.modules, module.__name__, module)  # dataclasses look their module up there
    exec(compile(source.replace(old, new), gate.__file__, "exec"), module.__dict__)
    return module


@pytest.mark.parametrize(
    ("old", "new", "lost"),
    [
        # keyword-only parameters: `expected_dry_run`
        ("            ok = VARKW in stub_kinds or p.name in stub_names\n", "            ok = True\n", "expected_dry_run"),
        # defaulted positional-or-keyword parameters taken through *args or not at all: `saved_answers`
        (
            "(by_name if p.has_default else by_position or p.name in stub_names)",
            "(True if p.has_default else by_position or p.name in stub_names)",
            "saved_answers",
        ),
    ],
)
def test_teeth_reverting_the_core_condition_loses_the_motivating_case(tmp_path, monkeypatch, old, new, lost):
    root = _canary(tmp_path, "violation")
    assert sum(1 for f in find_stub_signature_parity(root, use_git=False) if f.message.endswith(lost)) == 1
    mutant = _mutant(old, new, monkeypatch)
    assert sum(1 for f in mutant.find_stub_signature_parity(root, use_git=False) if f.message.endswith(lost)) == 0, "the mutant still bites"


def _justify_entries(path, seeded_by, branch):
    """Give each refreshed entry its reason: its own key, the seeding test, and the gate branch it exercises."""
    data = json.loads(path.read_text(encoding="utf-8"))
    for key, entry in data["entries"].items():
        entry["note"] = f"{key} is seeded by {seeded_by} to exercise the {branch} of the gate, and is not a defect in repo code."
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# ---- a scan of the tests alone -------------------------------------------------------------------------------------


_STORE = """
def fetch(conn, *, limit=10): ...


def put(conn, row, *, fast=False): ...


def drop(conn, key): ...


class Store:
    def load(self, key, *, fresh=False): ...


class Cached(Store):
    pass
"""

_BRANCH = """
import sys

if sys.platform == "win32":

    def lock(path, *, timeout=1): ...

else:

    def lock(path, *, timeout=1, mode=0): ...


try:
    from fast import scan
except ImportError:

    def scan(path): ...
"""


def _project(tmp_path: Path, test: str, **more: str) -> Path:
    """The ``tests`` folder of a project with a ``src`` layout; *more* are further files of the project, ``__`` for a slash."""
    files = {
        "pyproject.toml": "",
        "src/pkg/__init__.py": "",
        "src/pkg/store.py": _STORE,
        "src/pkg/branch.py": _BRANCH,
        "src/pkg/service.py": "import pkg.store as db\nfrom pkg.store import *\n",
        "tests/test_x.py": test,
        **{rel.replace("__", "/") + ".py": text for rel, text in more.items()},
    }
    return _corpus(tmp_path, files) / "tests"


@pytest.mark.parametrize(
    ("patch", "missing"),
    [
        ("monkeypatch.setattr(store, 'fetch', lambda conn: 1)", "limit"),
        ("monkeypatch.setattr('pkg.store.fetch', lambda conn: 1)", "limit"),
        ("monkeypatch.setattr(store.Store, 'load', lambda self, key: 1)", "fresh"),
        # a module that another module imported, as an attribute and in a text
        ("monkeypatch.setattr(service.db, 'fetch', lambda conn: 1)", "limit"),
        ("monkeypatch.setattr('pkg.service.db.fetch', lambda conn: 1)", "limit"),
        # a star import, an inherited method
        ("monkeypatch.setattr(service, 'fetch', lambda conn: 1)", "limit"),
        ("monkeypatch.setattr(store.Cached, 'load', lambda self, key: 1)", "fresh"),
        # a ``def`` below ``if``: neither of the two takes the stub, one of them does
        ("monkeypatch.setattr(branch, 'lock', lambda path: 1)", "timeout"),
        ("monkeypatch.setattr(branch, 'lock', lambda path, timeout=1: 1)", ""),
        # one may come from a package that nobody can look into
        ("monkeypatch.setattr(branch, 'scan', lambda: 1)", ""),
        ("monkeypatch.setattr(store, 'fetch', lambda conn, limit=1: 1)", ""),
        ("other.setattr(store, 'fetch', lambda conn: 1)", ""),
        ("setattr(store, 'fetch', lambda conn: 1)", ""),
    ],
)
def test_the_real_function_is_found_from_the_tests_folder(tmp_path, patch, missing):
    root = _project(tmp_path, f"from pkg import branch, service, store\n\n\ndef test_a(monkeypatch):\n    {patch}\n")
    found = find_stub_signature_parity(root, use_git=False)
    assert [f.message.rpartition("cannot accept ")[2] for f in found] == ([missing] if missing else [])


def test_a_finding_names_the_file_of_the_test_and_the_function_by_its_module(tmp_path):
    root = _project(tmp_path, "from pkg import service\n\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(service, 'fetch', lambda conn: 1)\n")
    (found,) = find_stub_signature_parity(root, use_git=False)
    assert (found.path, found.line) == ("test_x.py", 5)
    assert found.message == "test_a: stub lambda(conn) replaces pkg.store.fetch(conn, *, limit=...) but cannot accept limit"


@pytest.mark.parametrize(
    ("stub", "caller", "missing"),
    [
        # every caller passes the parameter by keyword, and ``**kwargs`` takes it
        ("lambda conn, **kw: 1", "from pkg.store import drop\ndrop(1, key=2)\ndrop(conn=1, key=2)\n", ""),
        ("lambda **kw: 1", "from pkg.store import drop\ndrop(conn=1, key=2)\n", ""),
        # one passes it by its place, one hands the function on, nobody calls it
        ("lambda conn, **kw: 1", "from pkg.store import drop\ndrop(1, 2)\ndrop(1, key=2)\n", "key"),
        ("lambda **kw: 1", "from pkg.store import drop\ndrop(1, key=2)\n", "conn"),
        ("lambda conn, **kw: 1", "from pkg.store import drop\ndrop(1, key=2)\nrun(drop)\n", "key"),
        ("lambda conn, **kw: 1", "", "key"),
        # without ``**kwargs`` the callers do not matter
        ("lambda conn: 1", "from pkg.store import drop\ndrop(1, key=2)\n", "key"),
    ],
)
def test_a_required_parameter_that_kwargs_takes_is_judged_by_the_callers(tmp_path, stub, caller, missing):
    test = f"from pkg import store\n\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(store, 'drop', {stub})\n"
    root = _project(tmp_path, test, src__pkg__caller=caller)
    found = find_stub_signature_parity(root, use_git=False)
    assert [f.message.rpartition("cannot accept ")[2] for f in found] == ([missing] if missing else [])
    beside_others = lockstep.run_in_step({"gate": lambda: find_stub_signature_parity(root, use_git=False)})["gate"].result()
    assert beside_others == found


def test_a_shared_pass_reads_again_only_the_files_that_can_hold_a_call(tmp_path, monkeypatch):
    """The callers were looked for in the bytes of every module, read from the disk after the pass had read them all."""
    from py_ci_shared import _real_functions

    test = "from pkg import store\n\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(store, 'drop', lambda conn, **kw: 1)\n"
    more = {f"src__pkg__other{i}": f"def other{i}(): ...\n" for i in range(5)}
    root = _project(tmp_path, test, src__pkg__caller="from pkg.store import drop as d\nd(1, key=2)\n", **more)
    read: list = []
    real = _real_functions.read_bytes_cached
    monkeypatch.setattr(_real_functions, "read_bytes_cached", lambda path: read.append(Path(path).name) or real(path))
    assert lockstep.run_in_step({"gate": lambda: find_stub_signature_parity(root, use_git=False)})["gate"].result() == []
    assert "caller.py" in read and not [name for name in read if name.startswith("other")]


def test_the_stub_is_the_one_that_the_name_means_there(tmp_path):
    test = (
        "from pkg import store\n\n\n"
        "def test_a(monkeypatch):\n    def fake(conn, *, limit=1): ...\n    monkeypatch.setattr(store, 'fetch', fake)\n\n\n"
        "def test_b(monkeypatch):\n    def fake(conn): ...\n    monkeypatch.setattr(store, 'fetch', fake)\n\n\n"
        "def test_c(monkeypatch, fake):\n    monkeypatch.setattr(store, 'fetch', fake)\n"
    )
    found = find_stub_signature_parity(_project(tmp_path, test), use_git=False)
    assert [f.message.partition(":")[0] for f in found] == ["test_b"]


def test_a_module_that_a_patch_leads_to_has_to_parse(tmp_path):
    test = "from pkg import bad\n\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(bad, 'fetch', lambda conn: 1)\n"
    root = _project(tmp_path, test, src__pkg__bad="def fetch(:\n", src__pkg__worse="def nobody_leads_here(:\n")
    with pytest.raises(UnparsedFilesError, match=r"src/pkg/bad\.py"):
        find_stub_signature_parity(root, use_git=False)
    assert find_stub_signature_parity(root, use_git=False, allow_unparsed=True) == []


def test_a_folder_that_imports_start_from_can_be_named(tmp_path):
    test = "import shared.store\n\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr('shared.store.fetch', lambda conn: 1)\n"
    root = _project(tmp_path, test, vendor__lib__shared__store=_STORE)
    assert find_stub_signature_parity(root, use_git=False) == []
    assert len(find_stub_signature_parity(root, use_git=False, package_roots=[tmp_path / "vendor" / "lib"])) == 1


_TWO_STUBS = (
    "import subprocess\n\nfrom pkg import store\n\n\ndef test_a(monkeypatch):\n"
    "    monkeypatch.setattr(store, 'fetch', lambda conn, limit=1: 1)\n"
    "    monkeypatch.setattr('pkg.store.put', lambda conn, row, **kw: 1)\n"
    "    monkeypatch.setattr(store, 'LIMIT', lambda: 1)\n"
    "    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: 1)\n"
)


def test_the_floor_of_stubs_that_lead_to_a_function_of_the_project(tmp_path):
    root = _project(tmp_path, _TWO_STUBS)
    assert_stub_signature_parity(root, use_git=False, min_judged=2)
    with pytest.raises(EmptyScanError, match=r"only 2 stub\(s\) under .* expected at least 3: check package_roots"):
        assert_stub_signature_parity(root, use_git=False, min_judged=3)


def test_the_pass_says_how_many_stubs_were_held_against_a_function(tmp_path):
    root = _project(tmp_path, _TWO_STUBS)
    with collect_notes() as notes:
        assert_stub_signature_parity(root, use_git=False)
    assert notes == ["2 stub(s) held against the real function, 1 more replace something of the project that is no plain def"]


def test_a_file_with_neither_setattr_nor_patch_is_not_walked(tmp_path, monkeypatch):
    """A patch site is `<patcher>.setattr(...)` or a `patch` call; a file spelling neither is skipped before its calls are visited."""
    (tmp_path / "real.py").write_text("def fetch(url, timeout):\n    return url\n", encoding="utf-8")
    (tmp_path / "test_plain.py").write_text("import real\n\n\ndef test_plain():\n    assert real.fetch('u', 1) == 'u'\n", encoding="utf-8")
    (tmp_path / "test_patch.py").write_text(
        "import real\n\n\ndef test_it(monkeypatch):\n    monkeypatch.setattr(real, 'fetch', lambda url: url)\n    assert real.fetch('u') == 'u'\n", encoding="utf-8"
    )
    seen: list[str] = []
    real_findings = gate._findings_in
    monkeypatch.setattr(gate, "_findings_in", lambda tree, rel, *a, **k: seen.append(rel) or real_findings(tree, rel, *a, **k))
    found = find_stub_signature_parity(tmp_path, use_git=False)
    assert [f.path for f in found] == ["test_patch.py"]
    assert sorted(seen) == ["test_patch.py"]


def test_a_shared_pass_parses_the_production_code_once_and_finds_the_same(tmp_path, monkeypatch):
    real = "class Store:\n    def load(self, key, *, fresh=False): ...\n\n\ndef save(row, *, fast): ...\n"
    use = "import pkg.store\n\ndef test_it(monkeypatch):\n    monkeypatch.setattr(pkg.store, 'save', lambda row: 1)\n    monkeypatch.setattr('pkg.store.Store.load', lambda self, key: 1)\n"
    files = {"pyproject.toml": "", "src/pkg/__init__.py": "", "src/pkg/store.py": real, "tests/test_a.py": use, "tests/test_b.py": use}
    root = _corpus(tmp_path / "project", files)
    alone = find_stub_signature_parity(root / "tests", use_git=False)
    assert len(alone) == 4
    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "0")
    source.clear_parse_cache()
    parsed: "list[str]" = []
    monkeypatch.setattr(source, "_on_parse", [lambda path: parsed.append(path.name)])
    checks = lockstep.SharedPass()
    shared = checks.add(find_stub_signature_parity, root / "tests", use_git=False)
    checks.add(scan_python, root, use_git=False)
    assert shared() == alone
    assert parsed.count("store.py") <= 2  # by the walk, and by the other gate where it asks after the cache let go of the file; not once more for each test
