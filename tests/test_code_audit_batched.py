"""The sliced run of the per-file code-audit scanners gives the findings of the whole run, and parses each file once for all of them."""

from __future__ import annotations

import ast
import inspect
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Optional

import pytest

from py_ci_shared._core import source as core_source
from py_ci_shared.code_audit import _batched, registry
from py_ci_shared.code_audit._base import Finding, _iter_py_files, file_in_tree, pinned_files

_SEEDED = {
    "pkg/a.py": "def f(x=[]):\n    x.append(1)\n    return x\n\n\ndef g(v=None):\n    v = v or {}\n    return v\n",
    "pkg/b.py": "def h():\n    try:\n        return 1\n    except:\n        pass\n\n\ndef k(y={}):\n    return y\n",
    "pkg/c.py": "import time\n\n\ndef slow(a, b=set()):\n    try:\n        return a\n    except Exception:\n        return None\n",
    "pkg/d.py": "def dup(a=None):\n    a = a or []\n    return a\n",
    "tests/test_e.py": "def test_x():\n    assert True\n\n\ndef test_y(z=[]):\n    assert z is not None\n",
    "tests/test_f.py": "def test_w():\n    for i in range(3):\n        assert i >= 0\n",
}


def _corpus(tmp_path: Path) -> Path:
    for rel, text in _SEEDED.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    return tmp_path


def _key(findings: "list[Finding]") -> list:
    return sorted((f.check, f.severity, f.file, f.line, f.detail) for f in findings)


def _run_one(root: Path, exclude: frozenset):
    def run_one(name: str):
        return registry._run_scanner(name, registry._SCANNERS[name], root, exclude)

    return run_one


def test_slices_keep_the_order_and_never_split_a_file(tmp_path: Path) -> None:
    files = []
    for i, size in enumerate([10, 10, 10, 50, 5, 5]):
        path = tmp_path / f"m{i}.py"
        path.write_text("x" * size, encoding="utf-8")
        files.append(path)
    assert _batched.batches_of(files, 25) == [files[0:2], files[2:3], files[3:4], files[4:6]]
    assert _batched.batches_of(files, 10_000) == [files]
    assert _batched.batches_of([], 10) == []


def test_no_budget_means_one_slice() -> None:
    assert _batched.slice_source_bytes(None) is None
    assert _batched.slice_source_bytes(0) is None
    assert _batched.slice_source_bytes(55 * 1000) == 1000
    assert _batched.slice_source_bytes(1) == 1


#: The per-file scanners the seeded corpus makes fire: the only ones whose findings the comparison below really compares.
FIRE_ON_THE_CORPUS = {"bare_except", "broad_except_swallow", "mutable_default", "tautological_is_not_none_only_test", "vacuous_assertion"}


def test_sliced_findings_equal_whole_findings(tmp_path: Path) -> None:
    root = _corpus(tmp_path)
    exclude = registry._DEFAULT_EXCLUDE_DIRS
    names = sorted(_batched.PER_FILE_SCANNERS)
    run_one = _run_one(root, exclude)
    whole: list[Finding] = []
    for name in names:
        found, error = run_one(name)
        assert error is None, (name, error)
        whole.extend(found)
    assert {finding.check for finding in whole} == FIRE_ON_THE_CORPUS
    sliced, failed = _batched.run_per_file(names, root, exclude, run_one, max_source_bytes=60)
    assert failed == {}
    assert _key(sliced) == _key(whole)


def test_each_file_is_parsed_once_for_all_scanners(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _corpus(tmp_path)
    exclude = registry._DEFAULT_EXCLUDE_DIRS
    names = ["mutable_default", "bare_except", "default_via_or", "broad_except_swallow"]
    assert set(names) <= _batched.PER_FILE_SCANNERS
    parsed: list[str] = []
    real = core_source._parse_text

    def counting(path, text):
        parsed.append(Path(path).name)
        return real(path, text)

    monkeypatch.setattr(core_source, "_parse_text", counting)
    core_source.clear_parse_cache()
    _batched.run_per_file(names, root, exclude, _run_one(root, exclude), max_source_bytes=60)
    files = len(list(_iter_py_files(root, exclude)))
    assert len(parsed) == files, parsed
    parsed.clear()
    core_source.clear_parse_cache()
    for name in names:
        core_source.clear_parse_cache()  # the memory-bound case: nothing survives from one scanner to the next
        _run_one(root, exclude)(name)
    assert len(parsed) == files * len(names)


def test_the_cache_is_emptied_between_slices(tmp_path: Path) -> None:
    root = _corpus(tmp_path)
    exclude = registry._DEFAULT_EXCLUDE_DIRS
    seen: list[int] = []
    inner = _run_one(root, exclude)

    def watching(name: str):
        seen.append(core_source.parse_cache_size())
        return inner(name)

    core_source.clear_parse_cache()
    _batched.run_per_file(["mutable_default"], root, exclude, watching, max_source_bytes=60)
    assert len(seen) > 1 and seen == [0] * len(seen), seen  # each slice starts from an empty cache: nothing of the one before is still held
    assert core_source.parse_cache_size() == 0


def test_a_scanner_that_raises_is_reported_and_left_out_of_later_slices(tmp_path: Path) -> None:
    root = _corpus(tmp_path)
    exclude = registry._DEFAULT_EXCLUDE_DIRS
    calls: list[str] = []

    def run_one(name: str):
        calls.append(name)
        if name == "boom":
            return [], "RuntimeError: boom"
        return [], None

    found, failed = _batched.run_per_file(["boom", "fine"], root, exclude, run_one, max_source_bytes=60)
    assert found == []
    assert failed == {"boom": "RuntimeError: boom"}
    assert calls.count("boom") == 1 and calls.count("fine") > 1


def test_run_all_in_one_process_gives_the_same_findings_sliced_or_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _corpus(tmp_path)
    checks = ["mutable_default", "bare_except", "default_via_or", "broad_except_swallow", "duplicate_function_body"]
    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "100000")
    whole, failed_whole = registry.run_all_checked(root, checks=checks, parallel=False)
    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "1")
    monkeypatch.setattr(_batched, "slice_source_bytes", lambda budget: 60)
    sliced, failed_sliced = registry.run_all_checked(root, checks=checks, parallel=False)
    assert failed_whole == failed_sliced == {}
    assert whole and _key(sliced) == _key(whole)
    monkeypatch.setattr(registry, "PER_FILE_SCANNERS", frozenset())
    unsliced, _ = registry.run_all_checked(root, checks=checks, parallel=False)
    assert _key(unsliced) == _key(whole)


def _loop_shape_problem(fn) -> Optional[str]:
    """Why *fn* is not one plain loop over the files with nothing carried from file to file, or None when it is."""
    target = fn.func if hasattr(fn, "func") else fn
    function = ast.parse(textwrap.dedent(inspect.getsource(target))).body[0]
    body = list(function.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    if hasattr(target, "per_file") and len(body) == 1 and ast.unparse(body[0]).startswith("return run_check("):
        return None  # a per-file check: ``run_check`` hands it one file at a time by construction
    if len(body) != 3:
        return f"{len(body)} statements besides the docstring; expected `findings = []`, the loop and `return findings`"
    first, loop, last = body
    if not (isinstance(first, (ast.Assign, ast.AnnAssign)) and ast.unparse(first).endswith("[]")):
        return "the first statement is not `findings = []`"
    if not (isinstance(loop, ast.For) and isinstance(loop.iter, ast.Call) and ast.unparse(loop.iter.func) == "_iter_py_files"):
        return "the second statement is not `for ... in _iter_py_files(...)`"
    if not isinstance(last, ast.Return):
        return "the last statement is not a return"
    return _reach_beyond_own_file(loop, target)


def test_every_listed_scanner_is_one_plain_loop_over_the_files() -> None:
    problems = {}
    for name in sorted(_batched.PER_FILE_SCANNERS):
        why = _loop_shape_problem(registry._BUILTIN_SCANNERS[name])
        if why is not None:
            problems[name] = why
    assert not problems, (
        "these scanners no longer look at one file at a time, so slicing the corpus could change what they find; "
        "take them out of code_audit/_batched.PER_FILE_SCANNERS (they then run over the whole corpus): " + repr(problems)
    )


def _looks_up(name: str, root: Path) -> bool:
    return file_in_tree(name, root) is not None


def _looks_around(name: str, root: Path) -> bool:
    return file_in_tree(name, root) is not None or any(root.rglob(f"{name}.py"))


def _scan_that_looks_up(root: Path) -> "list[object]":
    findings: list[object] = []
    for py in _iter_py_files(root, frozenset()):
        findings += [_looks_up(py.stem, root)]
    return findings


def _scan_that_looks_around(root: Path) -> "list[object]":
    findings: list[object] = []
    for py in _iter_py_files(root, frozenset()):
        findings += [_looks_around(py.stem, root)]
    return findings


def test_a_listed_scanner_may_look_a_module_up_and_nothing_more() -> None:
    """The rule of the test above on two scanners that differ only in what their helper does with ``root``."""
    assert _loop_shape_problem(_scan_that_looks_up) is None
    assert _loop_shape_problem(_scan_that_looks_around) == "the loop uses `root` other than to name the file"


def test_the_list_names_only_built_in_scanners() -> None:
    assert _batched.PER_FILE_SCANNERS <= set(registry._BUILTIN_SCANNERS)


def _helper_value_sliced(helper, root: Path, exclude: frozenset, max_source_bytes: int):
    """What the sliced run computes for *helper*: its value per slice, merged in corpus order."""
    merged = None
    files = list(_iter_py_files(root, exclude))
    for part in _batched.batches_of(files, max_source_bytes):
        with pinned_files(root, exclude, part):
            value = helper.index_inner(root, exclude)
        merged = value if merged is None else helper.index_merge(merged, value)
        core_source.clear_parse_cache()
    return merged


def test_every_corpus_index_merges_to_the_value_of_the_whole_corpus() -> None:
    root = Path(registry.__file__).parent  # a real corpus: this package's own code audit, ~110 modules
    exclude = registry._DEFAULT_EXCLUDE_DIRS
    helpers = [h for group in registry.INDEXED_SCANNERS.values() for h in group]
    assert helpers
    for helper in dict.fromkeys(helpers):
        whole = helper.index_inner(root, exclude)
        assert whole, f"{helper.__name__} found nothing in a corpus this large, so the comparison would prove nothing"
        assert _helper_value_sliced(helper, root, exclude, 40_000) == whole, helper.__name__


def test_a_summary_asked_for_inside_a_slice_without_its_whole_corpus_value_raises(tmp_path: Path) -> None:
    root = _corpus(tmp_path)
    exclude = registry._DEFAULT_EXCLUDE_DIRS
    helper = registry.INDEXED_SCANNERS["comment_names_missing_symbol"][0]
    with pinned_files(root, exclude, list(_iter_py_files(root, exclude))[:1]):
        with pytest.raises(RuntimeError, match="whole-corpus value"):
            helper(root, exclude)
    assert helper(root, exclude)  # outside a slice it answers from the corpus, as before


def test_indexed_scanners_give_the_same_findings_sliced_or_not(tmp_path: Path) -> None:
    root = Path(registry.__file__).parent
    exclude = registry._DEFAULT_EXCLUDE_DIRS
    run_one = _run_one(root, exclude)
    names = sorted(registry.INDEXED_SCANNERS)
    whole: list[Finding] = []
    for name in names:
        found, error = run_one(name)
        assert error is None, (name, error)
        whole.extend(found)
    sliced, failed = _batched.run_per_file([], root, exclude, run_one, max_source_bytes=40_000, indexed=registry.INDEXED_SCANNERS)
    assert failed == {}
    assert _key(sliced) == _key(whole)


def test_every_indexed_scanner_is_helpers_then_one_plain_loop() -> None:
    problems = {}
    for name, helpers in sorted(registry.INDEXED_SCANNERS.items()):
        why = _indexed_shape_problem(registry._BUILTIN_SCANNERS[name], {h.__name__ for h in helpers})
        if why is not None:
            problems[name] = why
    assert not problems, "an indexed scanner must call its summaries first and only then loop over the files, with nothing else reaching the corpus: " + repr(
        problems
    )


def _indexed_shape_problem(fn, helper_names: "set[str]") -> Optional[str]:
    target = fn.func if hasattr(fn, "func") else fn
    function = ast.parse(textwrap.dedent(inspect.getsource(target))).body[0]
    body = list(function.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    loops = [i for i, node in enumerate(body) if isinstance(node, ast.For)]
    if len(loops) != 1 or not isinstance(body[-1], ast.Return):
        return "expected exactly one loop and a final return"
    loop = body[loops[0]]
    if not (isinstance(loop.iter, ast.Call) and ast.unparse(loop.iter.func) == "_iter_py_files"):
        return "the loop is not over `_iter_py_files(...)`"
    for node in body[: loops[0]]:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name) and sub.id in {"root", "exclude_dirs"}:
                owner = next((c for c in ast.walk(node) if isinstance(c, ast.Call) and any(a is sub for a in c.args)), None)
                if owner is None or ast.unparse(owner.func) not in helper_names:
                    return f"{sub.id!r} is used before the loop other than as an argument of a declared summary"
    return _reach_beyond_own_file(loop, target)


_CALLS_THAT_REACH_OTHER_FILES = {
    "open",
    "Path",
    "scan_python",
    "_iter_py_files",
    "walk",
    "glob",
    "rglob",
    "iterdir",
    "exists",
    "is_file",
    "is_dir",
    "read_text",
    "read_bytes",
    "iter_files",
}


def _only_looks_a_module_up(helper: object) -> bool:
    """Whether the function *helper* gives its ``root`` to ``file_in_tree`` and to nothing else: that asks the disk, so every slice gets the same answer."""
    if not inspect.isfunction(helper):
        return False
    tree = ast.parse(textwrap.dedent(inspect.getsource(helper)))
    handed_on = {id(arg) for call in ast.walk(tree) if isinstance(call, ast.Call) and ast.unparse(call.func) == "file_in_tree" for arg in call.args}
    uses = [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "root"]
    return bool(uses) and all(id(use) in handed_on for use in uses)


def _reach_beyond_own_file(loop: ast.For, scanner: Callable[..., object]) -> Optional[str]:
    """Why the body of *loop* can see a file other than the one it is looping on, or None. Names in strings and docstrings do not count: only calls and the ``root`` name do."""
    body = ast.Module(body=loop.body, type_ignores=[])
    own_file = loop.target.id if isinstance(loop.target, ast.Name) else ""
    allowed: set[int] = set()
    for node in ast.walk(body):
        if isinstance(node, ast.Call):
            callee = ast.unparse(node.func)
            if callee.endswith("relative_to") or callee == "is_test_file" or _only_looks_a_module_up(scanner.__globals__.get(callee)):
                allowed.update(id(arg) for arg in node.args if isinstance(arg, ast.Name) and arg.id == "root")
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            own = isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == own_file
            if own and name in {"read_text", "read_bytes"}:
                continue  # reading the file the loop is on
            if name in _CALLS_THAT_REACH_OTHER_FILES:
                return f"the loop calls {name}()"
        elif isinstance(node, ast.Attribute) and node.attr == "parent":
            return "the loop reads .parent"
    for node in ast.walk(body):
        if isinstance(node, ast.Name) and node.id == "root" and id(node) not in allowed:
            return "the loop uses `root` other than to name the file"
    return None
