"""Tests for py_ci_shared.ci_install_covers_entry_imports."""

from __future__ import annotations

import gc
import os
import textwrap
import weakref
from pathlib import Path
from typing import Optional

import pytest
from _ci_project import PACKAGE, PYPROJECT

from py_ci_shared import _import_graph
from py_ci_shared._ci_install_parts import Repo
from py_ci_shared._core import Baseline, EmptyScanError, UnparsedFilesError
from py_ci_shared.ci_install_covers_entry_imports import (
    assert_ci_install_covers_entry_imports,
    assert_entry_imports_without_extras,
    blocked_import_names,
    find_ci_install_covers_entry_imports,
)

BOM = b"\xef\xbb\xbf"


def _workflow(steps: list[str], *, name: str = "nightly", extra: str = "") -> str:
    body = "".join(f"      - run: {s}\n" if "\n" not in s else "      - run: |\n" + textwrap.indent(s, "          ") + "\n" for s in steps)
    return (
        f"name: {name}\non:\n  schedule:\n    - cron: '0 3 * * *'\njobs:\n  nightly:\n    runs-on: ubuntu-latest\n{extra}"
        "    steps:\n      - uses: actions/checkout@v4\n      - uses: actions/setup-python@v5\n        with:\n          python-version: '3.11'\n" + body
    )


def _repo(tmp_path: Path, steps: list[str], *, files: Optional[dict[str, str]] = None, pyproject: str = PYPROJECT, workflow: Optional[str] = None) -> Path:
    for rel, text in {**PACKAGE, **(files or {})}.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    wf = tmp_path / ".github" / "workflows" / "nightly.yml"
    wf.parent.mkdir(parents=True, exist_ok=True)
    wf.write_text(workflow if workflow is not None else _workflow(steps), encoding="utf-8")
    return tmp_path


def _line_of(root: Path, needle: str) -> int:
    lines = (root / ".github" / "workflows" / "nightly.yml").read_text(encoding="utf-8").splitlines()
    return next(i for i, line in enumerate(lines, 1) if needle in line)


def test_reports_the_seeded_violation_naming_the_extra_the_import_and_the_chain(tmp_path):
    root = _repo(tmp_path, ['pip install -e ".[dev]"', "python -m mypkg.nightly"])
    (finding,) = find_ci_install_covers_entry_imports(root)
    assert (finding.path, finding.line, finding.rule) == (
        ".github/workflows/nightly.yml",
        _line_of(root, "python -m mypkg.nightly"),
        "ci-install-missing-entry-import",
    )
    message = finding.message
    assert "job 'nightly'" in message and "`python -m mypkg.nightly`" in message and "'pywt'" in message
    assert "mypkg/features.py:2" in message and "mypkg.nightly -> mypkg.features" in message
    assert "'pywavelets'" in message and "'all', 'signal' extra" in message


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    assert find_ci_install_covers_entry_imports(_repo(tmp_path, ['pip install -e ".[dev,signal]"', "python -m mypkg.nightly"])) == []


def test_a_bom_prefixed_workflow_is_reported_like_the_plain_one(tmp_path):
    plain = find_ci_install_covers_entry_imports(_repo(tmp_path / "a", ['pip install -e ".[dev]"', "python -m mypkg.nightly"]))
    root = _repo(tmp_path / "b", [], workflow=_workflow(['pip install -e ".[dev]"', "python -m mypkg.nightly"]))
    wf = root / ".github" / "workflows" / "nightly.yml"
    wf.write_bytes(BOM + wf.read_bytes())
    bom = find_ci_install_covers_entry_imports(root)
    assert [(f.line, f.message) for f in bom] == [(f.line, f.message) for f in plain] and len(plain) == 1


def test_an_unparsable_workflow_or_module_fails_by_name_unless_allowed(tmp_path):
    root = _repo(tmp_path, ['pip install -e ".[dev]"', "python -m mypkg.nightly"])
    (root / ".github" / "workflows" / "broken.yml").write_text("name: x\non: [push\njobs: {\n", encoding="utf-8")
    with pytest.raises(UnparsedFilesError, match=r"broken\.yml"):
        find_ci_install_covers_entry_imports(root)
    assert len(find_ci_install_covers_entry_imports(root, allow_unparsed=True)) == 1
    (root / ".github" / "workflows" / "broken.yml").unlink()
    (root / "mypkg" / "features.py").write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(UnparsedFilesError, match=r"features\.py"):
        find_ci_install_covers_entry_imports(root)


def test_the_floor_counts_readable_workflows_and_a_missing_pyproject_cannot_be_judged_around(tmp_path):
    root = _repo(tmp_path, ["python -m mypkg.nightly"])
    with pytest.raises(EmptyScanError, match="only 1 workflow"):
        find_ci_install_covers_entry_imports(root, min_files=2)
    (root / ".github" / "workflows" / "nightly.yml").unlink()
    with pytest.raises(EmptyScanError, match="only 0 workflow"):
        find_ci_install_covers_entry_imports(root)
    (root / "pyproject.toml").unlink()
    with pytest.raises(UnparsedFilesError, match="cannot read the project's dependencies"):
        find_ci_install_covers_entry_imports(root)


@pytest.mark.parametrize(
    "install",
    [
        pytest.param('pip install -e ".[dev,signal]"', id="two-extras"),
        pytest.param('pip install ".[signal]"', id="non-editable"),
        pytest.param('python -m pip install -e ".[all]"', id="self-referencing-extra"),
        pytest.param('uv pip install --system -e ".[signal]"', id="uv-pip"),
        pytest.param("pip install -e . && pip install pywavelets", id="the-distribution-by-name"),
        pytest.param("pip install -e . pywavelets>=1.4", id="the-distribution-with-a-specifier"),
        pytest.param('pip install -e ".[dev]" "pywavelets; python_version >= \'3.8\'"', id="the-distribution-with-a-marker"),
        pytest.param("pip install -r requirements.txt", id="requirements-file"),
        pytest.param("uv sync --extra signal", id="uv-sync-extra"),
        pytest.param("uv sync --extra dev --extra signal", id="uv-sync-two-extras"),
        pytest.param("uv sync --all-extras", id="uv-sync-all-extras"),
    ],
)
def test_every_install_form_that_provides_the_distribution_is_clean(tmp_path, install):
    root = _repo(tmp_path, [install, "python -m mypkg.nightly"], files={"requirements.txt": "-e .\npywavelets\n"})
    assert find_ci_install_covers_entry_imports(root) == []


@pytest.mark.parametrize(
    "steps",
    [
        pytest.param(['pip install -e ".[dev]"', "python -m mypkg.nightly --dry-run"], id="python-m"),
        pytest.param(["pip install -e .", "python -m mypkg.nightly"], id="no-extras"),
        pytest.param(['pip install -e ".[db]"', "python3.11 -m mypkg.nightly"], id="other-extra-and-versioned-python"),
        pytest.param(['pip install -e ".[dev]"', "python -u -m mypkg.nightly"], id="python-flag"),
        pytest.param(['pip install -e ".[dev]"', "FOO=1 python -m mypkg.nightly"], id="env-prefix"),
        pytest.param(['pip install -e ".[dev]"', "coverage run -m mypkg.nightly"], id="coverage-run"),
        pytest.param(['pip install -e ".[dev]"', "python scripts/run.py"], id="script"),
        pytest.param(['pip install -e ".[dev]"', "scripts/run.py --flag"], id="bare-script"),
        pytest.param(["uv sync", "uv run python -m mypkg.nightly"], id="uv-sync-without-extras"),
        pytest.param(["uv sync --extra dev", "uv run python -m mypkg.nightly"], id="uv-sync-other-extra"),
        pytest.param(["uv run python -m mypkg.nightly"], id="uv-run-alone"),
        pytest.param(["uv run --extra dev python -m mypkg.nightly"], id="uv-run-other-extra"),
        pytest.param(['pip install -e ".[dev]"', "python -m mypkg.nightly", 'pip install -e ".[signal]"'], id="the-install-comes-after-the-run"),
        pytest.param(['pip install -e ".[dev]"', "cd scripts && python run.py"], id="after-cd"),
        pytest.param(
            ['pip install -e ".[dev]"\npython -m mypkg.nightly \\\n  --tier "${{ inputs.tier || \'nightly\' }}"'],
            id="multi-line-with-an-unknown-expression-in-the-arguments",
        ),
    ],
)
def test_every_entry_form_that_runs_without_the_distribution_is_reported(tmp_path, steps):
    files = {"scripts/run.py": "import mypkg.features\n"}
    root = _repo(tmp_path, steps, files=files)
    found = find_ci_install_covers_entry_imports(root)
    assert len(found) == 1 and "'pywavelets'" in found[0].message


def test_uv_sync_installs_the_default_dev_group_unless_told_not_to(tmp_path):
    ruff = {"mypkg/features.py": "import ruff\n"}
    only = PYPROJECT.replace('signal = ["pywavelets"]', 'signal = ["ruff"]')
    assert find_ci_install_covers_entry_imports(_repo(tmp_path / "a", ["uv sync", "uv run python -m mypkg.nightly"], files=ruff, pyproject=only)) == []
    (finding,) = find_ci_install_covers_entry_imports(
        _repo(tmp_path / "b", ["uv sync --no-dev", "uv run --no-sync python -m mypkg.nightly"], files=ruff, pyproject=only)
    )
    assert "'ruff'" in finding.message and "'signal' extra" in finding.message


def test_a_job_that_does_not_install_the_project_or_reads_an_install_it_cannot_evaluate_is_not_judged(tmp_path):
    assert find_ci_install_covers_entry_imports(_repo(tmp_path / "a", ["pip install numpy", "python -m mypkg.nightly"])) == []
    assert find_ci_install_covers_entry_imports(_repo(tmp_path / "b", ['pip install -e ".[dev]"', "poetry install", "python -m mypkg.nightly"])) == []
    assert find_ci_install_covers_entry_imports(_repo(tmp_path / "c", ['pip install -e ".[dev]" -r "$REQS"', "python -m mypkg.nightly"])) == []


def test_only_declared_distributions_are_judged_never_core_stdlib_or_undeclared_imports(tmp_path):
    features = "import os\nimport json\nimport numpy\nimport requests\nfrom . import nightly\n"
    root = _repo(tmp_path, ['pip install -e ".[dev]"', "python -m mypkg.nightly"], files={"mypkg/features.py": features})
    assert find_ci_install_covers_entry_imports(root) == []


@pytest.mark.parametrize(
    "features",
    [
        pytest.param("try:\n    import pywt\nexcept ImportError:\n    pywt = None\n", id="try-except"),
        pytest.param("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import pywt\n", id="TYPE_CHECKING"),
        pytest.param("def transform(x):\n    import pywt\n    return pywt\n", id="function-level"),
        pytest.param("import pywt  # optional-import-ok: only used by the signal extra's own entry\n", id="allow-comment"),
        pytest.param("try:\n    import pywt\n    HAS = True\nexcept ImportError:\n    HAS = False\nif HAS:\n    import pywt as p2\n", id="flag"),
    ],
)
def test_guarded_imports_do_not_make_the_entry_need_the_extra(tmp_path, features):
    root = _repo(tmp_path, ['pip install -e ".[dev]"', "python -m mypkg.nightly"], files={"mypkg/features.py": features})
    assert find_ci_install_covers_entry_imports(root) == []


def test_a_test_file_that_importorskips_the_package_first_is_skipped_not_broken(tmp_path):
    files = {"tests/test_a.py": 'import pytest\n\npytest.importorskip("pywt")\n\nimport pywt\n'}
    assert find_ci_install_covers_entry_imports(_repo(tmp_path, ['pip install -e ".[dev]"', "pytest tests"], files=files)) == []
    unguarded = {"tests/test_a.py": "import pytest\n\nimport pywt\n"}
    assert len(find_ci_install_covers_entry_imports(_repo(tmp_path / "b", ['pip install -e ".[dev]"', "pytest tests"], files=unguarded))) == 1


def test_a_folder_whose_conftest_importorskips_the_package_is_skipped_with_all_its_files(tmp_path):
    """mlframe's neural tests import torch at the top; their conftest skips the folder in a job without it."""
    files = {"tests/test_plain.py": "import mypkg\n", "tests/waves/test_w.py": "import pywt\n", "tests/waves/deep/test_d.py": "import pywt\n"}
    steps = ['pip install -e ".[dev]"', "pytest tests"]
    skips = {**files, "tests/waves/conftest.py": 'import pytest\n\npytest.importorskip("pywt")\n'}
    assert find_ci_install_covers_entry_imports(_repo(tmp_path / "skips", steps, files=skips)) == []
    assert len(find_ci_install_covers_entry_imports(_repo(tmp_path / "does_not", steps, files=files))) == 1


def test_only_what_the_entry_reaches_at_module_level_counts(tmp_path):
    lazy = {"mypkg/nightly.py": "def main():\n    from . import features\n    return features\n"}
    assert find_ci_install_covers_entry_imports(_repo(tmp_path / "a", ['pip install -e ".[dev]"', "python -m mypkg.nightly"], files=lazy)) == []
    other = {"mypkg/nightly.py": "x = 1\n", "mypkg/elsewhere.py": "import pywt\n"}
    assert find_ci_install_covers_entry_imports(_repo(tmp_path / "b", ['pip install -e ".[dev]"', "python -m mypkg.nightly"], files=other)) == []
    deep = {"mypkg/nightly.py": "from .a import b\n", "mypkg/a/__init__.py": "", "mypkg/a/b.py": "from .. import features\n"}
    (finding,) = find_ci_install_covers_entry_imports(_repo(tmp_path / "c", ['pip install -e ".[dev]"', "python -m mypkg.nightly"], files=deep))
    assert "mypkg.nightly -> mypkg.a.b -> mypkg.features" in finding.message


def test_a_package_entry_runs_its_main_module_and_the_package_init(tmp_path):
    files = {"mypkg/__main__.py": "from . import features\n", "mypkg/nightly.py": "x = 1\n"}
    (finding,) = find_ci_install_covers_entry_imports(_repo(tmp_path, ['pip install -e ".[dev]"', "python -m mypkg"], files=files))
    assert "'pywt'" in finding.message
    init = {"mypkg/__init__.py": "import pywt\n"}
    assert len(find_ci_install_covers_entry_imports(_repo(tmp_path / "b", ['pip install -e ".[dev]"', "python -m mypkg.nightly"], files=init))) == 1


def test_two_imports_and_two_entries_of_one_distribution_make_one_finding_at_the_first_entry(tmp_path):
    files = {"mypkg/nightly.py": "from . import features, more\n", "mypkg/more.py": "import pywt\n"}
    root = _repo(tmp_path, ['pip install -e ".[dev]"', "python -m mypkg.nightly", "python -m mypkg.nightly --again"], files=files)
    (finding,) = find_ci_install_covers_entry_imports(root)
    assert "and 1 more import(s)" in finding.message
    assert finding.line == _line_of(root, "python -m mypkg.nightly")


def test_a_composite_action_that_installs_the_extra_counts(tmp_path):
    action = tmp_path / ".github" / "actions" / "setup" / "action.yml"
    action.parent.mkdir(parents=True)
    action.write_text('name: setup\nruns:\n  using: composite\n  steps:\n    - shell: bash\n      run: pip install -e ".[signal]"\n', encoding="utf-8")
    workflow = _workflow([]) + "      - uses: ./.github/actions/setup\n      - run: python -m mypkg.nightly\n"
    assert find_ci_install_covers_entry_imports(_repo(tmp_path, [], workflow=workflow)) == []
    action.write_text(action.read_text(encoding="utf-8").replace(".[signal]", ".[dev]"), encoding="utf-8")
    assert len(find_ci_install_covers_entry_imports(_repo(tmp_path, [], workflow=workflow))) == 1


def test_working_directory_and_a_script_next_to_its_own_modules(tmp_path):
    files = {"tools/run.py": "import helper\n", "tools/helper.py": "import pywt\n"}
    workflow = _workflow(['pip install -e ".[dev]"', "python run.py"]).replace(
        "      - run: python run.py\n", "      - run: python run.py\n        working-directory: tools\n"
    )
    (finding,) = find_ci_install_covers_entry_imports(_repo(tmp_path, [], files=files, workflow=workflow))
    assert "tools/helper.py:1" in finding.message


def test_pytest_entries_follow_each_test_file_unless_switched_off_or_ignored(tmp_path):
    files = {
        "tests/test_a.py": "import pywt\n\n\ndef test_a():\n    pass\n",
        "tests/slow/test_b.py": "import zstandard\n",
        "tests/conftest.py": "import zstandard\n",
    }
    steps = ['pip install -e ".[dev]"', "pytest tests"]
    root = _repo(tmp_path, steps, files=files)
    found = find_ci_install_covers_entry_imports(root)
    assert len(found) == 2
    assert {f.message.split("imports ")[1].split(" ")[0] for f in found} == {"'pywt'", "'zstandard'"}
    assert find_ci_install_covers_entry_imports(root, include_pytest=False) == []
    ignored = _repo(tmp_path / "b", ['pip install -e ".[dev]"', "pytest tests --ignore=tests/slow --ignore tests/conftest.py"], files=files)
    (only,) = find_ci_install_covers_entry_imports(ignored)
    assert "'pywt'" in only.message
    one_file = _repo(tmp_path / "c", ['pip install -e ".[dev]"', "python -m pytest tests/slow/test_b.py::test_x -q -k expr"], files=files)
    (single,) = find_ci_install_covers_entry_imports(one_file)
    assert "'zstandard'" in single.message and "tests/slow/test_b.py" in single.message
    no_paths = _repo(tmp_path / "d", ['pip install -e ".[dev]"', "pytest -q"], files=files)  # it searches the folder it is started in
    assert len(find_ci_install_covers_entry_imports(no_paths)) == 2


def _justify_entries(path: Path, where: str, branch: str) -> None:
    """Replace each refreshed note with a reason that names its own key and the test that seeds it."""
    import json

    data = json.loads(path.read_text(encoding="utf-8"))
    for key, entry in data["entries"].items():
        entry["note"] = f"{key}: the finding is seeded by {where} to exercise the {branch} of the gate, and it is not a defect in repo code."
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def test_name_map_and_exclude_and_the_assert(tmp_path):
    files = {"mypkg/features.py": "import fancywavelets\n"}
    root = _repo(tmp_path, ['pip install -e ".[dev]"', "python -m mypkg.nightly"], files=files)
    assert find_ci_install_covers_entry_imports(root) == []
    (finding,) = find_ci_install_covers_entry_imports(root, name_map={"fancywavelets": "pywavelets"})
    assert "'fancywavelets'" in finding.message
    assert find_ci_install_covers_entry_imports(root, name_map={"fancywavelets": "pywavelets"}, exclude=("nightly.yml",), min_files=0) == []
    with pytest.raises(AssertionError, match=r"nightly\.yml:\d+"):
        assert_ci_install_covers_entry_imports(root, name_map={"fancywavelets": "pywavelets"})
    baseline = tmp_path / "baseline.json"
    Baseline(baseline, gate="ci_install_covers_entry_imports").enforce(
        find_ci_install_covers_entry_imports(root, name_map={"fancywavelets": "pywavelets"}), refresh=True, grow=True
    )
    _justify_entries(
        baseline,
        "tests/test_ci_install_covers_entry_imports.py::test_name_map_and_exclude_and_the_assert",
        "missing-entry-import check for a name-mapped distribution",
    )
    assert_ci_install_covers_entry_imports(root, name_map={"fancywavelets": "pywavelets"}, baseline_path=baseline)


# --------------------------------------------------------------------------------------------------------------------
# the dynamic twin


def test_blocked_import_names_cover_the_extras_beyond_the_core_dependencies(tmp_path):
    root = _repo(tmp_path, [])
    names = blocked_import_names(root, ["signal"], name_map={"pywt": "pywavelets"})
    assert "pywt" in names and "pywavelets" in names and "zstandard" not in names and "numpy" not in names
    assert "pywt" in blocked_import_names(root, ["signal"]), "the built-in alias table knows pywt without any installed metadata"
    both = blocked_import_names(root, ["signal", "db"], name_map={"pywt": "pywavelets"})
    assert {"pywt", "zstandard"} <= set(both)
    through_all = blocked_import_names(root, ["all"], name_map={"pywt": "pywavelets"})
    assert {"pywt", "zstandard"} <= set(through_all)


def test_blocked_import_names_refuse_an_unknown_extra_and_a_block_that_blocks_nothing(tmp_path):
    root = _repo(tmp_path, [])
    with pytest.raises(AssertionError, match="no extra named"):
        blocked_import_names(root, ["nope"])
    with pytest.raises(AssertionError, match="nothing would be blocked"):
        blocked_import_names(root, [])


def _dynamic_repo(tmp_path: Path, features: str, pyproject: Optional[str] = None) -> Path:
    files = {
        "fakewavelets.py": "VALUE = 1\n",
        "mypkg/__init__.py": "",
        "mypkg/features.py": features,
        "mypkg/cli.py": "import sys\nfrom . import features\n\nif __name__ == '__main__':\n    assert sys.argv[1:] == ['--dry-run'], sys.argv\n    raise SystemExit(0)\n",
    }
    root = _repo(tmp_path, [], files=files, pyproject=(pyproject or PYPROJECT).replace('"pywavelets"', '"fake-wavelets"'))
    return root


def test_an_entry_that_imports_a_blocked_extra_fails_to_start_and_names_it(tmp_path):
    root = _dynamic_repo(tmp_path, "import fakewavelets\n")
    mapping = {"fakewavelets": "fake-wavelets"}
    with pytest.raises(AssertionError, match=r"import mypkg.features exited 1[\s\S]*blocked by the test: fakewavelets"):
        assert_entry_imports_without_extras(root, ["mypkg.features"], ["signal"], name_map=mapping)
    assert_entry_imports_without_extras(root, ["mypkg.features"], ["db"], name_map=mapping)


def test_the_entries_run_concurrently_and_the_failures_keep_the_order_of_the_entries(tmp_path):
    files = {
        "fakewavelets.py": "VALUE = 1\n",
        "mypkg/__init__.py": "",
        "mypkg/ok.py": "VALUE = 1\n",
        "mypkg/bad_one.py": "import fakewavelets\n",
        "mypkg/bad_two.py": "import fakewavelets\n",
    }
    root = _repo(tmp_path, [], files=files, pyproject=PYPROJECT.replace('"pywavelets"', '"fake-wavelets"'))
    mapping = {"fakewavelets": "fake-wavelets"}
    entries = ["mypkg.bad_two", "mypkg.ok", "mypkg.bad_one"]
    messages = []
    for workers in (1, 3):
        with pytest.raises(AssertionError) as raised:
            assert_entry_imports_without_extras(root, entries, ["signal"], name_map=mapping, workers=workers)
        messages.append(str(raised.value))
    assert messages[0] == messages[1]
    assert messages[0].index("import mypkg.bad_two") < messages[0].index("import mypkg.bad_one")
    assert "mypkg.ok" not in messages[0].split("fail to start:")[1]


def test_an_availability_probe_sees_a_blocked_extra_as_absent_while_its_import_fails(tmp_path):
    """pyutilz-style ``find_spec(name) is not None`` must be False for a blocked package, as on a core-only install."""
    probe = (
        "import importlib.util\n"
        "try:\n"
        "    found = importlib.util.find_spec('fakewavelets') is not None\n"
        "except ModuleNotFoundError:\n"
        "    found = True\n"
        "if found:\n"
        "    raise SystemExit('probe reported present')\n"
        "import fakewavelets\n"
    )
    root = _dynamic_repo(tmp_path, probe)
    with pytest.raises(AssertionError, match=r"import mypkg.features exited 1[\s\S]*blocked by the test: fakewavelets") as excinfo:
        assert_entry_imports_without_extras(root, ["mypkg.features"], ["signal"], name_map={"fakewavelets": "fake-wavelets"})
    assert "probe reported present" not in str(excinfo.value)


def test_a_guarded_import_starts_without_the_extra_and_arguments_reach_the_entry(tmp_path):
    root = _dynamic_repo(tmp_path, "try:\n    import fakewavelets\nexcept ImportError:\n    fakewavelets = None\n")
    assert_entry_imports_without_extras(root, ["mypkg", ["mypkg.cli", "--dry-run"]], ["signal"], name_map={"fakewavelets": "fake-wavelets"})
    with pytest.raises(AssertionError, match=r"run mypkg\.cli --wrong exited 1"):
        assert_entry_imports_without_extras(root, [["mypkg.cli", "--wrong"]], ["signal"], name_map={"fakewavelets": "fake-wavelets"})


def test_every_failing_entry_is_listed_not_just_the_first(tmp_path):
    root = _dynamic_repo(tmp_path, "import fakewavelets\n")
    with pytest.raises(AssertionError, match=r"2 entry\(ies\) fail") as info:
        assert_entry_imports_without_extras(root, ["mypkg.features", ["mypkg.cli", "--dry-run"]], ["signal"], name_map={"fakewavelets": "fake-wavelets"})
    assert "import mypkg.features" in str(info.value) and "run mypkg.cli --dry-run" in str(info.value)


def _single_process_repo(tmp_path):
    files = {
        "fakewavelets.py": "VALUE = 1\n",
        "mypkg/__init__.py": "",
        "mypkg/ok.py": "VALUE = 1\n",
        "mypkg/bad_one.py": "import fakewavelets\n",
        "mypkg/bad_two.py": "import fakewavelets\n",
        "mypkg/exits.py": "raise SystemExit(0)\n",
    }
    return _repo(tmp_path, [], files=files, pyproject=PYPROJECT.replace('"pywavelets"', '"fake-wavelets"'))


def test_single_process_reports_the_same_failures_in_the_same_order_as_one_interpreter_per_entry(tmp_path):
    root = _single_process_repo(tmp_path)
    mapping = {"fakewavelets": "fake-wavelets"}
    entries = ["mypkg.bad_two", "mypkg.ok", "mypkg.bad_one", "mypkg.exits"]
    messages = []
    for single in (False, True):
        with pytest.raises(AssertionError) as raised:
            assert_entry_imports_without_extras(root, entries, ["signal"], name_map=mapping, single_process=single)
        messages.append(str(raised.value))
    assert len(messages) == 2  # both modes ran, so the loop below judges two messages
    for message in messages:
        assert message.index("import mypkg.bad_two") < message.index("import mypkg.bad_one")
        assert "2 entry(ies) fail to start" in message
        assert "blocked by the test: fakewavelets" in message
        assert "mypkg.ok" not in message.split("fail to start:")[1]
        assert "mypkg.exits" not in message.split("fail to start:")[1]


def test_single_process_passes_when_nothing_is_blocked_and_refuses_a_run_entry(tmp_path):
    root = _single_process_repo(tmp_path)
    mapping = {"fakewavelets": "fake-wavelets"}
    assert_entry_imports_without_extras(root, ["mypkg.ok", "mypkg.bad_one", "mypkg.exits"], ["db"], name_map=mapping, single_process=True)
    with pytest.raises(AssertionError, match="module names only"):
        assert_entry_imports_without_extras(root, ["mypkg.ok", ["mypkg.ok", "--x"]], ["signal"], name_map=mapping, single_process=True)


def test_the_sibling_probe_is_asked_once_per_directory_and_name_per_index(tmp_path, monkeypatch):
    """Each import statement of a script paid the sibling test's three file-system probes again."""
    from py_ci_shared import _import_graph as graph

    (tmp_path / "helper.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "script_a.py").write_text("import helper\nimport helper as h2\n", encoding="utf-8")
    (tmp_path / "script_b.py").write_text("import helper\n", encoding="utf-8")
    calls: list[tuple[str, str]] = []
    real = graph.is_sibling
    monkeypatch.setattr(graph, "is_sibling", lambda path, top: calls.append((path.name, top)) or real(path, top))
    index = graph.ModuleIndex([tmp_path])
    assert [index.is_sibling(tmp_path / name, "helper") for name in ("script_a.py", "script_a.py", "script_b.py")] == [True, True, True]
    assert index.is_sibling(tmp_path / "script_a.py", "missing") is False
    assert len(calls) == 2  # (directory, helper) once for the three questions, (directory, missing) once


def test_one_module_index_serves_every_entry_with_the_same_roots(tmp_path):
    """Each entry of each workflow job built two indexes (roots resolved, modules re-probed); one per distinct root list is shared for the scan."""
    from py_ci_shared.ci_install_covers_entry_imports import _Run

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    run = _Run(repo=Repo(tmp_path), declared=None, name_map={}, include_pytest=False)  # type: ignore[arg-type]
    first = run.module_index([tmp_path, tmp_path / "src"])
    assert run.module_index([tmp_path, tmp_path / "src"]) is first
    assert run.module_index([tmp_path]) is not first
    assert first.resolve("pkg")  # still an ordinary index


def _old(root: Path) -> None:
    """The parse cache does not trust a file that was written a moment ago."""
    for path in root.rglob("*.py"):
        os.utime(path, (1_600_000_000, 1_600_000_000))


def test_in_a_shared_pass_the_same_is_found_and_no_file_is_parsed_again(tmp_path, monkeypatch):
    """The gate runs last over ten thousand files that the pass has just parsed; it takes what they load from the pass, a flag of another file included."""
    from py_ci_shared._core import source
    from py_ci_shared._core.perfile import run_checks

    files = {"mypkg/flags.py": "HAS = False\n", "mypkg/nightly.py": "from mypkg import features\nfrom mypkg.flags import HAS\nif HAS:\n    import absent\n"}
    root = _repo(tmp_path, ['pip install -e ".[dev]"', "python -m mypkg.nightly"], files=files)
    (root / "broken_and_never_started.py").write_text("def (:\n", encoding="utf-8")
    _old(root)
    with pytest.raises(AssertionError) as alone:
        assert_ci_install_covers_entry_imports(root)
    source.clear_parse_cache()
    parsed: list[str] = []
    monkeypatch.setattr(source, "_on_parse", [lambda path: parsed.append(Path(path).name)])
    outcome = run_checks({"entries": lambda: assert_ci_install_covers_entry_imports.per_file(root), "again": lambda: assert_ci_install_covers_entry_imports.per_file(root)})
    for name in ("entries", "again"):
        with pytest.raises(AssertionError) as shared:
            outcome[name].result()
        assert str(shared.value) == str(alone.value)
    assert "features.py" in parsed
    assert [name for name in set(parsed) if parsed.count(name) > 1] == []


def test_the_chain_is_built_for_a_finding_only(tmp_path, monkeypatch):
    """It was built for each import of each file that a job loads, most of them installed: the gate took ten minutes over a large repository."""
    from py_ci_shared import ci_install_covers_entry_imports as module

    built: list[Path] = []
    real = module.chain
    monkeypatch.setattr(module, "chain", lambda parents, leaf, index: built.append(leaf) or real(parents, leaf, index))
    assert find_ci_install_covers_entry_imports(_repo(tmp_path / "a", ['pip install -e ".[dev,signal]"', "python -m mypkg.nightly"])) == []
    assert built == []
    assert len(find_ci_install_covers_entry_imports(_repo(tmp_path / "b", ['pip install -e ".[dev]"', "python -m mypkg.nightly"]))) == 1
    assert len(built) == 1


def test_the_packages_around_a_file_come_outermost_first_and_without_the_file_itself(tmp_path):
    from py_ci_shared._core.folders import Folders

    inner = tmp_path / "top" / "a" / "b"
    inner.mkdir(parents=True)
    for folder in (tmp_path / "top", tmp_path / "top" / "a", inner):
        (folder / "__init__.py").write_text("", encoding="utf-8")
    folders = Folders()
    inits = [tmp_path / "top" / "__init__.py", tmp_path / "top" / "a" / "__init__.py", inner / "__init__.py"]
    assert folders.package_files(inner / "mod.py") == inits
    assert folders.package_files(inner / "__init__.py") == inits[:2]
    assert folders.package_files(tmp_path / "script.py") == []


def test_the_import_graph_is_freed_with_the_scan_and_does_not_wait_for_the_garbage_collector(tmp_path, monkeypatch):
    root = _repo(tmp_path, ['pip install -e ".[dev]"', "python -m mypkg.nightly", "pytest"])
    made: "list[weakref.ref[object]]" = []
    for kind in (_import_graph.Loader, _import_graph.Sources):

        def noting(self, *args, _start=kind.__init__, **kwargs):
            made.append(weakref.ref(self))
            _start(self, *args, **kwargs)

        monkeypatch.setattr(kind, "__init__", noting)
    collecting = gc.isenabled()
    gc.disable()
    try:
        assert len(find_ci_install_covers_entry_imports(root)) >= 1
        assert len(made) >= 2 and [type(one()).__name__ for one in made if one() is not None] == []
    finally:
        if collecting:
            gc.enable()
