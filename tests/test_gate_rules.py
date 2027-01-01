"""The rules for gates hold for the gates of this package and, through the pytest plugin, for those of every repository that installs it."""

from __future__ import annotations

import ast
import subprocess
import sys
from collections import Counter

import pytest

from py_ci_shared.gate_rules import RULES, assert_gate_rules, find_gate_rule_breaks, find_plugin_switched_off, rule_breaks_in

pytest_plugins = ["pytester"]


def _rules(text: str) -> "list[str]":
    return sorted(rule for _, rule, _ in rule_breaks_in(ast.parse(text)))


@pytest.mark.parametrize(
    "body, rules",
    [
        ("import ast\ndef gate(tree):\n    return list(ast.walk(tree))\n", ["own-walk"]),
        ("from ast import walk as go\ndef gate(tree):\n    return list(go(tree))\n", ["own-walk"]),
        ("import ast\nclass Seen(ast.NodeVisitor):\n    pass\n", ["own-walk"]),
        ("import ast\ndef gate(path):\n    return ast.parse(path.read_text())\n", ["own-parse"]),
        ("import ast\ndef gate():\n    return ast.parse('x = 1')\n", []),
        ("import ast\ndef gate(text):\n    return ast.parse(text, mode='eval')\n", []),
        ("from py_ci_shared._core import scan_python\ndef gate(root):\n    return scan_python(root)\n", ["whole-repository"]),
        ("def gate(root):\n    for path in root.rglob('*.md'):\n        path.read_text()\n", ["reads-in-a-loop"]),
        ("def gate(root):\n    files = sorted(root.glob('*'))\n    return [open(path) for path in files]\n", ["reads-in-a-loop"]),
        ("def gate(root):\n    for path in root.glob('*.y*ml'):\n        path.read_text()\n", []),
        ("def gate(root):\n    for path in root.glob('**/*.yml'):\n        path.read_text()\n", ["reads-in-a-loop"]),
        ("def gate(root):\n    for path in root.glob('*.py'):\n        path.read_text()\n", ["reads-in-a-loop"]),
        ("import os\ndef gate(root):\n    return [name for name in os.walk(root)]\n", []),
    ],
)
def test_each_rule_sees_its_break_and_no_other(body, rules):
    assert _rules(body) == rules
    assert set(rules) <= RULES.keys()


def test_a_place_may_say_why(tmp_path):
    (tmp_path / "g.py").write_text("import ast\ndef gate(tree):\n    # gate-rule-ok: a tree of its own\n    return list(ast.walk(tree))\n", encoding="utf-8")
    assert find_gate_rule_breaks(tmp_path) == []
    (tmp_path / "g.py").write_text("import ast\ndef gate(tree):\n    return list(ast.walk(tree))  # gate-rule-ok:\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="own-walk"):
        assert_gate_rules([tmp_path / "g.py"])


_GATE = """
import ast
from py_ci_shared._core.lockstep import SharedPass

gates = SharedPass()

def test_gate():
    assert ast.parse({source}) is not None
"""


def _outcomes(pytester) -> "Counter[str]":
    result = pytester.runpytest_subprocess("-p", "no:randomly", "--no-cov", "-q")
    return Counter(result.parseoutcomes())


@pytest.mark.parametrize("folder", ["tests", "tests/test_meta"])
def test_a_repository_is_held_to_the_rules_without_asking(pytester, folder):
    """No table, no conftest: the package is installed, and that is enough."""
    place = pytester.path / folder
    place.mkdir(parents=True)
    (place / "test_gate.py").write_text(_GATE.format(source="open(__file__).read()"), encoding="utf-8")
    result = pytester.runpytest_subprocess("-p", "no:randomly", "--no-cov")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*own-parse*"])
    (place / "test_gate.py").write_text(_GATE.format(source="'x = 1'"), encoding="utf-8")
    pytester.runpytest_subprocess("-p", "no:randomly", "--no-cov").assert_outcomes(passed=2)


def test_ordinary_tests_are_left_alone(pytester):
    pytester.makepyfile(test_plain="import ast\n\ndef test_it():\n    assert list(ast.walk(ast.parse(open(__file__).read())))\n")
    assert _outcomes(pytester) == {"passed": 1}


def test_the_budgets_hold_without_a_conftest_and_one_there_goes_first(pytester):
    folder = pytester.path / "tests" / "test_meta"
    folder.mkdir(parents=True)
    corpus = pytester.mkdir("corpus")
    for number in range(30):
        (corpus / f"m{number}.py").write_text(f"x = {number}\n", encoding="utf-8")
    (folder / "test_gate.py").write_text(
        "from pathlib import Path\nfrom py_ci_shared._core.source import parse_file\n\n"
        "def test_gate():\n    names = [f'corpus/m{n}.py' for n in range(30)]\n    assert all(parse_file(Path(name)) for name in names)\n",
        encoding="utf-8",
    )
    result = pytester.runpytest_subprocess("-p", "no:randomly", "--no-cov")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*parsed 30 files outside the shared pass, over the budget of 25*"])
    (folder / "conftest.py").write_text("from py_ci_shared.meta_memory_budget import parse_budget_fixture\nmeta_parse_budget = parse_budget_fixture(limit=30)\n", encoding="utf-8")
    pytester.runpytest_subprocess("-p", "no:randomly", "--no-cov").assert_outcomes(passed=2)


def _found(folder, **modules: str) -> "list[tuple[str, str]]":
    for name, text in modules.items():
        (folder / f"{name}.py").write_text(text, encoding="utf-8")
    return [(one.rule, one.message.split()[0]) for one in find_gate_rule_breaks(folder)]


_SCAN = """
from checks import gates
from py_ci_shared._core import findings_over

def _judge(parsed):
    return [n for n in parsed.lines if "bad" in n]

def find_bad(root):
    return findings_over(root, _judge)

bad = gates.add(find_bad, ".")

def test_nothing_is_bad():
    assert not bad()
"""


def test_a_scan_that_nobody_saw_find_anything_is_a_break(tmp_path):
    assert _found(tmp_path, test_scan=_SCAN) == [("no-example", "find_bad")]


@pytest.mark.parametrize(
    "proof",
    [
        "def test_it_sees(tmp_path):\n    assert find_bad(tmp_path) == ['bad']\n",
        "from other import _judge\n\ndef test_it_sees(tmp_path):\n    assert len(_judge(tmp_path)) == 1\n",
        "import pytest\n\ndef test_it_sees(tmp_path):\n    with pytest.raises(AssertionError):\n        find_bad(tmp_path)\n",
    ],
)
def test_an_example_in_any_module_of_the_gates_is_enough(tmp_path, proof):
    assert _found(tmp_path, test_scan=_SCAN, test_proof=proof) == []


@pytest.mark.parametrize(
    "no_proof",
    [
        "def test_it_sees(tmp_path):\n    assert find_bad(tmp_path) == []\n",  # finds nothing there either
        "def test_it_sees():\n    assert len(find_bad('.')) == 3\n",  # the repository, no example
        "def test_other(tmp_path):\n    assert len(other(tmp_path)) == 1\n",
    ],
)
def test_a_test_that_shows_no_finding_is_no_example(tmp_path, no_proof):
    assert _found(tmp_path, test_scan=_SCAN, test_proof=no_proof) == [("no-example", "find_bad")]


def test_a_scan_in_the_body_of_a_test_needs_a_function_that_can_be_tried(tmp_path):
    inline = "def test_names(root):\n    for path in root.glob('*'):\n        assert 'bad' not in path.read_text()\n"
    assert sorted(_found(tmp_path, test_scan=inline)) == [("no-example", "test_names"), ("reads-in-a-loop", "test_names")]


def test_a_pattern_that_is_tried_on_a_text_is_an_example(tmp_path):
    scan = "import re\n\n_BAD = re.compile('bad')\n\ndef test_names(path):\n    assert not [_BAD.search(one.read_text()) for one in path.glob('*.md')]\n"
    assert _found(tmp_path, test_scan=scan) == [("no-example", "test_names")]
    assert _found(tmp_path, test_scan=scan + "\n\ndef test_it_sees():\n    assert _BAD.search('a bad one')\n") == []


def test_what_hands_its_files_to_a_shared_gate_needs_no_example(tmp_path):
    wired = (
        "from checks import gates\nfrom py_ci_shared._core.perfile import run_check\n\ndef _check():\n    from py_ci_shared.naive_utcnow import assert_no_naive_utcnow\n\n"
        "    return assert_no_naive_utcnow.per_file('src')\n\ndef _scan():\n    run_check(_check())\n\nscan = gates.add(_scan)\n"
    )
    assert _found(tmp_path, test_scan=wired) == []


def test_what_only_lists_the_files_is_no_scan(tmp_path):
    lists = "from shared import find_bad\n\ndef _files(root):\n    return sorted(root.glob('*.py'))\n\ndef test_none(root):\n    assert not find_bad(_files(root))\n"
    assert _found(tmp_path, test_scan=lists) == []


def test_a_marker_excuses_a_scan_without_an_example(tmp_path):
    marked = _SCAN.replace("def find_bad", "# gate-rule-ok: the registry has its own proof\ndef find_bad")
    assert _found(tmp_path, test_scan=marked) == []


@pytest.mark.parametrize("where", ["x = 1  # gate-rule-ok: once it walked\n", "# gate-rule-ok: once it walked\n# and more\nx = 1\n"])
def test_a_marker_that_excuses_nothing_is_a_break(tmp_path, where):
    assert _found(tmp_path, test_scan=where) == [("needless-marker", "`gate-rule-ok`")]


def test_the_name_of_the_marker_in_a_text_is_no_marker(tmp_path):
    assert _found(tmp_path, test_scan="x = '# gate-rule-ok: reason'\n") == []


@pytest.mark.parametrize(
    "name, text",
    [
        ("pyproject.toml", "[tool.pytest.ini_options]\naddopts = '-q -p no:py_ci_shared'\n"),
        (".github/workflows/ci.yml", "env:\n  PYTEST_DISABLE_PLUGIN_AUTOLOAD: 1\n"),
        ("scripts/run.sh", "PY_CI_SHARED_NESTED_RUN=1 pytest\n"),
    ],
)
def test_a_setting_that_takes_the_plugin_away_is_found(tmp_path, name, text):
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_text(text, encoding="utf-8")
    assert [one.rule for one in find_plugin_switched_off(tmp_path)] == ["plugin-off"]


@pytest.mark.parametrize("text", ["# never use -p no:py_ci_shared\n", "run: PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest -p py_ci_shared.pytest_plugin\n", "run: pytest -p no:py_ci_shared.other\n"])
def test_a_setting_that_keeps_the_plugin_is_left_alone(tmp_path, text):
    (tmp_path / ".pre-commit-config.yaml").write_text(text, encoding="utf-8")
    assert find_plugin_switched_off(tmp_path) == []


_PASS = """
from py_ci_shared._core.lockstep import SharedPass

gates = SharedPass()
one = gates.add(int, "1")

def test_gate():
    assert one() == 1
"""


def test_a_shared_pass_refuses_to_run_without_the_plugin(pytester, monkeypatch):
    monkeypatch.delenv("PY_CI_SHARED_NESTED_RUN", raising=False)
    pytester.makepyfile(test_gate=_PASS)
    off = pytester.runpytest_subprocess("-p", "no:randomly", "-p", "no:py_ci_shared", "--no-cov")
    off.assert_outcomes(failed=1)
    off.stdout.fnmatch_lines(["*has switched off the plugin of py-ci-shared*"])
    pytester.runpytest_subprocess("-p", "no:randomly", "--no-cov").assert_outcomes(passed=2)


@pytest.mark.parametrize("first", ["", "import pytest\n"])
def test_a_program_that_a_test_starts_may_use_a_shared_pass(first):
    """It inherits the variable that says which test runs, but runs no pytest, also when it imports it as many gates do."""
    ran = subprocess.run([sys.executable, "-c", first + _PASS + "\nassert one() == 1\nprint('done')"], capture_output=True, text=True, check=False)
    assert ran.stdout.strip() == "done", ran.stderr


def test_a_run_of_one_module_sees_the_example_in_another(pytester):
    pytester.makepyfile(checks="from py_ci_shared._core.lockstep import SharedPass\ngates = SharedPass()\n")
    pytester.makepyfile(test_scan=_SCAN.replace('add(find_bad, ".")', 'add(find_bad, "corpus")').replace("_core import findings_over", "_core.perfile import collected_over").replace("findings_over(root, _judge)", "collected_over(root, _judge)[0]"))
    (pytester.mkdir("corpus") / "m.py").write_text("x = 1\n", encoding="utf-8")
    run = ("-p", "no:randomly", "--no-cov", "test_scan.py")
    alone = pytester.runpytest_subprocess(*run)
    alone.assert_outcomes(passed=1, failed=1)
    alone.stdout.fnmatch_lines(["*no-example*find_bad*"])
    pytester.makepyfile(test_proof="import ast\nfrom test_scan import find_bad\n\ndef test_it_sees(tmp_path):\n    assert len(find_bad(tmp_path)) == 1\n\ndef free(t):\n    return ast.walk(t)\n")
    pytester.runpytest_subprocess(*run).assert_outcomes(passed=2)


_TWICE = """
import time
from pathlib import Path
from py_ci_shared._core.lockstep import SharedPass

gates = SharedPass()

{marker}
def _slow(root, name):
    time.sleep(0.2)
    return name

def test_gate():
    assert [_slow(Path("."), name) for name in {names}]
"""


@pytest.mark.skipif(not hasattr(sys, "monitoring"), reason="the watch needs sys.monitoring of Python 3.12")
@pytest.mark.parametrize("names, marker, failed", [("'aaaa'", "", 1), ("'abcd'", "", 0), ("'aaaa'", "# repeats-ok: it waits for a server", 0)])
def test_a_gate_that_works_twice_fails_and_says_where(pytester, names, marker, failed):
    pytester.makepyfile(test_gate=_TWICE.format(names=names, marker=marker))
    result = pytester.runpytest_subprocess("-p", "no:randomly", "--no-cov")
    result.assert_outcomes(passed=2 - failed, failed=failed)
    if failed:
        result.stdout.fnmatch_lines(["*_slow: 3 calls again*"])
