"""A write into ``globals()`` that arrives, a docstring that denies a caller, and closures that are stored or used up."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.code_audit.closures import scan_late_binding_closures
from py_ci_shared.code_audit.docstring_names_a_caller_that_does_not_call import scan_docstring_names_a_caller_that_does_not_call
from py_ci_shared.code_audit.locals_globals_output import scan_locals_globals_as_output


def _found(scan, tmp_path: Path, source: str) -> int:
    (tmp_path / "m.py").write_text(source, encoding="utf-8")
    return len(scan(tmp_path))


@pytest.mark.parametrize(
    "source",
    [
        "from cfg import read\n\nread('a.ini', object=globals())\n",
        "from cfg import read\n\nread('a.ini', object=locals())\n",
        "from cfg import read\n\ndef f():\n    global KEY\n    read('a.ini', variables='KEY', object=globals())\n    return KEY\n",
    ],
)
def test_a_write_that_arrives(tmp_path, source):
    assert _found(scan_locals_globals_as_output, tmp_path, source) == 0


@pytest.mark.parametrize("which", ["globals", "locals"])
def test_a_write_that_a_local_of_the_function_never_sees(tmp_path, which):
    source = f"from cfg import read\n\ndef f(key=None):\n    read('a.ini', variables='key, secret', object={which}())\n    return key\n"
    assert _found(scan_locals_globals_as_output, tmp_path, source) == 1


def _with_claim(claim: str, run: str) -> str:
    return f'def helper():\n    """{claim}"""\n\ndef go():\n    helper()\n\n{run}'


@pytest.mark.parametrize(
    ("claim", "run"),
    [
        ("Not called by `run()`, only by `go()`.", "def run():\n    pass\n"),
        ("Must never be called from `run()`: it holds the lock.", "def run():\n    pass\n"),
        ("No longer called from `run()`.", "def run():\n    pass\n"),
        ("Called from `run()`.", "def run():\n    threading.Thread(target=helper).start()\n"),
        ("Called from `run()`.", "def run(pool, xs):\n    return pool.map(helper, xs)\n"),
        ("Called from `run()`.", "from m import helper as h\n\ndef run():\n    h()\n"),
    ],
)
def test_a_claim_that_is_true_or_denied(tmp_path, claim, run):
    assert _found(scan_docstring_names_a_caller_that_does_not_call, tmp_path, _with_claim(claim, run)) == 0


def test_a_claim_after_a_denial_in_another_sentence_is_still_judged(tmp_path):
    source = _with_claim("This is not cheap. Called from `run()`.", "def run():\n    pass\n")
    assert _found(scan_docstring_names_a_caller_that_does_not_call, tmp_path, source) == 1


@pytest.mark.parametrize(
    "body",
    ["    if x:\n        out[x] = lambda: x\n", "    try:\n        out[x] = lambda: x\n    finally:\n        pass\n", "    yield lambda: x\n"],
)
def test_a_closure_stored_inside_a_block_or_yielded(tmp_path, body):
    source = "def f(xs, out):\n  for x in xs:\n" + body
    assert _found(scan_late_binding_closures, tmp_path, source) == 1


@pytest.mark.parametrize(
    "source",
    [
        "def f(xs, ws):\n    return [sorted(ws, key=lambda w: w[x]) for x in xs]\n",
        "def f(xs, ws):\n    return [list(map(lambda w: w + x, ws)) for x in xs]\n",
        "def f(xs, df):\n    return [df.apply(lambda r: r[x]) for x in xs]\n",
        "def f(xs):\n    for x in xs:\n        return lambda: x\n",
        "def f(xs, ws, out):\n    for x in xs:\n        same = lambda w: w == x\n        out.append(sum(map(same, ws)))\n",
        "def f(xs, out):\n    for x in xs:\n        out.append(lambda ys: [x for x in ys])\n",
    ],
)
def test_a_closure_that_is_done_with_before_the_next_iteration(tmp_path, source):
    assert _found(scan_late_binding_closures, tmp_path, source) == 0


def test_a_closure_that_a_comprehension_stores_is_reported(tmp_path):
    assert _found(scan_late_binding_closures, tmp_path, "def f(xs):\n    return [lambda: x for x in xs]\n") == 1
