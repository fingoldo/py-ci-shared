"""The judge that conftest.py puts behind every scanner test: it has to report a scanner that reads the spelling or mistreats the marker, and nothing else."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from py_ci_shared import code_audit
from py_ci_shared.code_audit import Finding, is_line_exempt

from . import _same_verdict as same

_COPIED = """    results = []
    for r in rows:
        if r.get("score", 0) > limit:
            value = r["score"] * 2
            if value > 100:
                value = 100
            results.append({"id": r["id"], "value": value, "flag": True})
        else:
            results.append({"id": r["id"], "value": 0, "flag": False})
"""
_MORE = "".join(f"    extra_{k} = sum(row * {k} for row in rows)\n    results.append(extra_{k})\n" for k in range(8))

#: For each pair in ``KNOWN`` a sample on which the rewrite changes the verdict.
SHOWN = {
    ("broad_except_swallow", "prose"): {"mod.py": "def f():\n    try:\n        g()\n    except Exception:\n        pass\n"},
    ("comment_cites_absolute_line", "strings"): {"m.py": '"""Doc first line.\n\nSee line 42 here.\n"""\nx = 1\n'},
    ("duplicate_function_body", "inline"): {"a.py": "def f():\n    x = 1\n    return x + 2\n\n\ndef g():\n    x = 1\n    return x + 2\n"},
    ("getattr_unknown_attribute", "local"): {
        "facade.py": 'import sys\nfrom math import sqrt\n\n\ndef use():\n    facade = sys.modules[__name__]\n    return getattr(facade, "sqrt", sqrt)(4)\n'
    },
    ("near_duplicate_function_body", "inline"): {
        "a.py": f"def part(rows, limit):\n{_COPIED}    return results\n",
        "c.py": f"def host(rows, limit):\n{_COPIED}{_MORE}    return results\n",
    },
    ("possibly_dead_import", "local"): {"mod.py": "from helper import used, dead\n\n\ndef f():\n    return used()\n"},
    **{
        ("stale_test_spy_arity", kind): {
            "caller.py": "from prod import build_rows\n\n\ndef go():\n    build_rows(1, 2, 3, 4)\n",
            "prod.py": "def build_rows(tables, cid, node, memo=None):\n    pass\n",
            "test_caller.py": "from unittest.mock import patch\n\n\ndef spy(tables, cid, node):\n    ...\n\n\ndef test_go():\n"
            "    with patch('caller.build_rows', side_effect=spy):\n        ...\n",
        }
        for kind in ("alias", "from-as", "local")
    },
    ("stale_test_spy_arity", "from"): {
        "caller.py": "import prod\n\n\ndef go():\n    prod.build_rows(1, 2, 3, 4)\n",
        "prod.py": "def build_rows(tables, cid, node, memo=None):\n    pass\n",
        "test_caller.py": "from unittest.mock import patch\n\n\ndef spy(tables, cid, node):\n    ...\n\n\ndef test_go():\n"
        "    with patch('prod.build_rows', side_effect=spy):\n        ...\n",
    },
    ("stale_source_citation", "strings"): {"db/helpers.py": "a = 1\n", "user.py": 'def f():\n    """Kept in step with db/gone.py:10."""\n'},
    ("timing_literal_in_call", "extract"): {"client.py": "def make():\n    return Retrying(backoff=2.5)\n"},
    ("undeclared_import", "local"): {"web/bad.py": "import pandas as pd\n\n\ndef f():\n    return pd.DataFrame()\n"},
    ("unit_suffix_mismatch", "inline"): {"obs.py": "def record(totals):\n    work_s = totals['minutes']\n    return work_s\n"},
    ("vacuous_empty_pattern_match", "inline"): {
        "mod.py": "def ready(n):\n    specs = [build(i) for i in range(n)]\n    return all(spec.ok for spec in specs)\n"
    },
}


def _sample(key: str, files: "dict[str, str]", scanner: "same.Scanner | None" = None) -> same.Sample:
    return same.Sample(key, scanner or same.registered()[key], "sample", {rel: text.encode("utf-8") for rel, text in files.items()}, {})


def test_every_known_pair_has_a_sample():
    assert set(SHOWN) == set(same.KNOWN)


@pytest.mark.parametrize("pair", same.KNOWN, ids="-".join)
def test_a_known_pair_still_changes_the_verdict(pair):
    """Remove a pair from ``KNOWN`` once it passes: the entry would hide the next defect."""
    key, kind = pair
    changed, _ = same.judge(_sample(key, SHOWN[pair]))
    assert kind in changed, f"{pair} no longer changes the verdict: remove it from KNOWN"


def _sleeps(root: Path, spelled: str, exempt: "re.Pattern[str] | None" = None) -> "list[Finding]":
    """A scanner that knows ``time.sleep`` by the text *spelled* and reads a marker by the pattern *exempt*."""
    path = root / "mod.py"
    lines = path.read_text(encoding="utf-8").splitlines()
    calls = [node for node in ast.walk(ast.parse("\n".join(lines))) if isinstance(node, ast.Call) and ast.unparse(node.func) == spelled]
    lines_found = [call.lineno for call in calls if exempt is None or not exempt.search(lines[call.lineno - 1])]
    return [Finding(check="sleeps", severity="Low", file="mod.py", line=line, snippet=lines[line - 1], detail="") for line in lines_found]


SLEEPY = {"mod.py": "import time\n\ntime.sleep(5)\n"}


def test_a_scanner_that_reads_the_spelling_is_reported():
    problems = same.problems(_sample("sleeps", SLEEPY, lambda root: _sleeps(root, "time.sleep")))
    assert [re.findall(r"after the rewrite '([\w-]+)'", problem) for problem in problems] == [["alias"], ["from"], ["from-as"]]
    assert "from time import sleep\nsleep(5)" in problems[1], "the message shows the code that the scanner misses"


def test_a_scanner_that_reads_the_text_is_reported():
    def by_text(root: Path) -> "list[Finding]":
        lines = (root / "mod.py").read_text(encoding="utf-8").split("\n")
        numbers = [number for number, line in enumerate(lines, 1) if 'open("a.txt")' in line]
        return [Finding(check="opens", severity="Low", file="mod.py", line=number, snippet="", detail="") for number in numbers]

    changed, _ = same.judge(_sample("opens", {"mod.py": 'handle = open("a.txt")\n'}, by_text))
    assert set(changed) == {"names", "strings", "split"}, "the tree rewrites start from the text of ast.unparse, which writes 'a.txt'"


@pytest.mark.parametrize(
    ("pattern", "problems"),
    [
        (r"audit-exempt: other", []),  # never on the line: such a scanner reads no marker
        (r"audit-exempt: sleeps", ["sleeps reads the marker itself", "a marker with the reason 'xxxxxxxxxxxxxxxxxxx'", "a marker with the reason ''"]),
        (r"audit-exempt: sleeps -- .{20}", ["sleeps reads the marker itself"]),
    ],
)
def test_a_scanner_that_mistreats_the_marker_is_reported(pattern, problems):
    _, marker = same.judge(_sample("sleeps", SLEEPY, lambda root: _sleeps(root, "time.sleep", re.compile(pattern))))
    assert len(marker) == len(problems) and all(text.startswith(start) for text, start in zip(marker, problems)), marker


def test_a_scanner_listed_as_reading_the_marker_has_to_read_it(monkeypatch):
    monkeypatch.setattr(same, "READS_THE_MARKER", frozenset({"sleeps"}))
    _, marker = same.judge(_sample("sleeps", SLEEPY, lambda root: _sleeps(root, "time.sleep")))
    assert marker == ["sleeps does not read the marker itself: correct READS_THE_MARKER"]


def test_a_sample_is_judged_once():
    sample = _sample("sleeps", {"mod.py": "import time\n\ntime.sleep(6)\n"}, lambda root: _sleeps(root, "time.sleep"))
    assert same.problems(sample) and not same.problems(sample)


def test_the_scanner_calls_of_a_test_are_noted(tmp_path, _samples):
    (tmp_path / "mod.py").write_text("import math\n\nbad = x == math.nan\n", encoding="utf-8")
    assert len(code_audit.scan_nan_equality(tmp_path)) == 1
    assert [(sample.key, sorted(sample.files)) for sample in _samples] == [("nan_equality", ["mod.py"])]


@pytest.mark.parametrize("folder", ["git repository", "several folders", "many files", "no file"])
def test_a_folder_that_cannot_be_copied_faithfully_is_no_sample(folder, tmp_path):
    root = tmp_path / "root"
    (root / ".git" if folder == "git repository" else root).mkdir(parents=True)
    for number in range({"many files": 13, "no file": 0}.get(folder, 1)):
        (root / f"mod_{number}.py").write_text("x = 1\n", encoding="utf-8")
    options = {"consumer_roots": [tmp_path]} if folder == "several folders" else {}
    assert same.sample_of("sleeps", is_line_exempt, (root,), options) is None
    if folder == "several folders":
        assert same.sample_of("sleeps", is_line_exempt, (root,), {}) is not None
